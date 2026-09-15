"""
Integration tests for presentation and resume-interview routes.

Uses FastAPI TestClient. The upload endpoints are tested directly. For the
voice endpoints, STT is mocked and the engines' LLM is swapped for a scripted
fake so no real API calls happen.
"""

import io
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import main
from app.database import Base, get_db
from app.dialogue_persistence import SQLDialoguePersistence, dialogue_persistence_factory
from app.owner_persistence import SQLOwnerPersistence, get_owner_persistence
from app.routes import presentation as pres_route
from app.routes import resume_interview as ri_route


class ScriptedLLM:
    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        low = prompt.lower()
        sys = (system_prompt or "").lower()
        if "generate" in low and "questions" in low:
            return json.dumps({"questions": ["What was the impact?", "Why this approach?"]})
        if "presentation coach preparing" in low:
            return json.dumps({
                "focus_points": ["Clear opening"], "opening_tip": "State your goal.",
                "estimated_minutes": 2, "encouragement": "You've got this.",
            })
        if "analyzing a resume" in sys or "hiring manager preparing" in low:
            return json.dumps({
                "candidate_name": "Jane Doe", "target_role": "Backend Engineer",
                "key_skills": ["Python"], "notable_projects": ["Payments API"],
                "experience_highlights": ["Acme"], "areas_to_probe": ["Scaling"],
                "opening_question": "Tell me about your Payments API work at Acme.",
            })
        # scoring (presentation or interview)
        if "strict presentation coach" in low:
            return json.dumps({
                "category_scores": {
                    "structure": 60, "clarity": 55, "delivery_confidence": 50,
                    "grammar": 55, "pronunciation": 55, "filler_control": 45, "pace": 58, "slide_coverage": 65,
                    "engagement": 52, "qa_handling": 48,
                },
                "overall_score": 54, "top_actions": ["Reduce fillers", "Closing", "Slow down"],
                "strengths": ["Covered slides"], "confidence_note": "Be definite.",
                "summary": "Needs polish.",
            })
        return json.dumps({
            "category_scores": {
                "resume_relevance": 62, "structure_star": 48, "technical_depth": 55,
                "communication": 60, "grammar": 60, "pronunciation": 60, "pace": 58,
                "confidence": 50, "professionalism": 70,
            },
            "overall_score": 57, "top_actions": ["Use STAR", "Metrics", "Concise"],
            "strengths": ["Professional"], "confidence_note": "Lead with outcomes.",
            "summary": "Unstructured.",
        })

    def chat(self, context, user_message, max_tokens=None, temperature=None):
        context.add_user_message(user_message)
        reply = "Can you give a concrete example?"
        context.add_assistant_message(reply)
        return reply


@pytest.fixture()
def client(monkeypatch):
    # Mock STT for both routes at its single shared source.
    from tests._evidence import LONG_SPEECH

    async def fake_transcribe(audio_bytes, filename):
        return LONG_SPEECH
    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", fake_transcribe)

    # Force both engines to use the scripted LLM from construction, so /start
    # (which calls the LLM to plan) never hits the real API.
    scripted = ScriptedLLM()
    orig_pres_init = pres_route.PresentationEngine.__init__
    orig_ri_init = ri_route.ResumeInterviewEngine.__init__

    def pres_init(self, db, llm=None):
        orig_pres_init(self, db, llm=scripted)

    def ri_init(self, db, llm=None):
        orig_ri_init(self, db, llm=scripted)

    monkeypatch.setattr(pres_route.PresentationEngine, "__init__", pres_init)
    monkeypatch.setattr(ri_route.ResumeInterviewEngine, "__init__", ri_init)

    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(test_engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    def override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    def override_dialogue_factory():
        db = TestingSession()
        try:
            yield lambda mode: SQLDialoguePersistence(db, mode)
        finally:
            db.close()

    def override_owner_persistence():
        db = TestingSession()
        try:
            yield SQLOwnerPersistence(db)
        finally:
            db.close()

    main.app.dependency_overrides[get_db] = override_db
    main.app.dependency_overrides[dialogue_persistence_factory] = override_dialogue_factory
    main.app.dependency_overrides[get_owner_persistence] = override_owner_persistence
    test_client = TestClient(main.app)
    try:
        yield test_client
    finally:
        main.app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=test_engine)
        test_engine.dispose()


def _make_pptx_bytes():
    from pptx import Presentation
    prs = Presentation()
    layout = prs.slide_layouts[1]
    s = prs.slides.add_slide(layout)
    s.shapes.title.text = "Intro"
    s.placeholders[1].text = "Our goal"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def test_presentation_full_flow(client):
    # Upload
    files = {"file": ("deck.pptx", _make_pptx_bytes(), "application/vnd.openxmlformats-officedocument.presentationml.presentation")}
    r = client.post("/api/presentation/upload", files=files)
    assert r.status_code == 200, r.text
    data = r.json()
    artifact_id = data["artifact_id"]
    assert data["slide_count"] == 1

    # Start (inject scripted LLM after engine is created)
    r = client.post("/api/presentation/start", json={"artifact_id": artifact_id, "mode": "full"})
    assert r.status_code == 200, r.text
    session_id = str(r.json()["session_id"])

    # Delivery
    files = {"audio": ("rec.webm", b"x" * 2000, "audio/webm")}
    r = client.post(
        "/api/presentation/message",
        files=files,
        data={"session_id": session_id, "client_turn_id": "delivery-1"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["user_text"]

    # A repeated upload replays instead of recording a second delivery chunk.
    replay = client.post(
        "/api/presentation/message",
        files={"audio": ("rec.webm", b"x" * 2000, "audio/webm")},
        data={"session_id": session_id, "client_turn_id": "delivery-1"},
    )
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True

    # Q&A
    r = client.post(f"/api/presentation/{session_id}/qa/start")
    assert r.status_code == 200, r.text
    assert "question" in r.json()

    files = {"audio": ("rec.webm", b"x" * 2000, "audio/webm")}
    r = client.post(
        f"/api/presentation/{session_id}/qa/answer",
        files=files,
        data={"client_turn_id": "qa-answer-1"},
    )
    assert r.status_code == 200, r.text

    # Finish
    r = client.post(f"/api/presentation/{session_id}/finish")
    assert r.status_code == 200, r.text
    report = r.json()
    assert report["overall_score"] == 54
    assert len(report["top_actions"]) == 3


def test_resume_interview_full_flow(client):
    # Upload a .txt resume
    resume = b"Jane Doe\nExperience\nBackend Engineer at Acme\nBuilt a Payments API\nSkills\nPython"
    files = {"file": ("resume.txt", resume, "text/plain")}
    r = client.post("/api/resume-interview/upload", files=files)
    assert r.status_code == 200, r.text
    artifact_id = r.json()["artifact_id"]

    # Start
    r = client.post("/api/resume-interview/start", json={"artifact_id": artifact_id})
    assert r.status_code == 200, r.text
    session_id = str(r.json()["session_id"])

    # Complete all five assessed phases (two meaningful answers each).
    files = {"audio": ("rec.webm", b"x" * 2000, "audio/webm")}
    for index in range(10):
        r = client.post(
            "/api/resume-interview/message",
            files=files,
            data={"session_id": session_id, "client_turn_id": f"answer-{index + 1}"},
        )
        assert r.status_code == 200, r.text
        assert "response_text" in r.json()
    assert r.json()["is_closing"] is True

    # End
    r = client.post(f"/api/resume-interview/{session_id}/end")
    assert r.status_code == 200, r.text
    report = r.json()
    assert report["overall_score"] == 57
    assert "resume_relevance" in report["category_scores"]


def test_upload_rejects_empty(client):
    files = {"file": ("deck.pptx", b"", "application/octet-stream")}
    r = client.post("/api/presentation/upload", files=files)
    assert r.status_code == 400
