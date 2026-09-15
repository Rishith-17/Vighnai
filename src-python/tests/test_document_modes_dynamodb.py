"""Owner-scoped contracts for the document-driven modes.

Uploaded decks and resumes were previously stored globally, so any authenticated
caller could start a session against another user's document and read its
content back through the report. These tests prove that is no longer possible.
"""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth import UserContext
from app.dialogue_persistence import DynamoDBDialoguePersistence, dialogue_persistence_factory
from app.dynamodb_client import DynamoDBClientAdapter
from app.dynamodb_repository import DynamoDBRepository
from app.owner_persistence import DynamoDBOwnerPersistence, get_owner_persistence
from app.routes import presentation as presentation_routes
from app.routes import resume_interview as resume_routes
from tests._evidence import LONG_SPEECH
from tests.test_dynamodb_repository import RecordingDynamoClient

RESUME_BYTES = (
    b"Jane Doe\nExperience\nBackend Engineer at Acme\nBuilt a Payments API\nSkills\nPython"
)


class DocumentLLM:
    def __init__(self) -> None:
        self.score_calls = 0

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        low = prompt.lower()
        system = (system_prompt or "").lower()
        if "generate" in low and "questions" in low:
            return json.dumps({"questions": ["What was the impact?", "Why this approach?"]})
        if "presentation coach preparing" in low:
            return json.dumps({
                "focus_points": ["Clear opening"], "opening_tip": "State your goal.",
                "estimated_minutes": 2, "encouragement": "You've got this.",
            })
        if "analyzing a resume" in system or "hiring manager preparing" in low:
            return json.dumps({
                "candidate_name": "Jane Doe", "target_role": "Backend Engineer",
                "key_skills": ["Python"], "notable_projects": ["Payments API"],
                "experience_highlights": ["Acme"], "areas_to_probe": ["Scaling"],
                "opening_question": "Tell me about your Payments API work at Acme.",
            })
        self.score_calls += 1
        if "strict presentation coach" in low:
            return json.dumps({
                "category_scores": {
                    "structure": 60, "clarity": 55, "delivery_confidence": 50, "grammar": 55,
                    "pronunciation": 55, "filler_control": 45, "pace": 58, "slide_coverage": 65,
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


def _deck_bytes() -> bytes:
    from pptx import Presentation

    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "Confidential roadmap"
    slide.placeholders[1].text = "Private revenue target"
    buffer = io.BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


@pytest.fixture()
def document_api(monkeypatch):
    identifiers = iter(f"opaque-doc-{index}" for index in range(1000))
    repository = DynamoDBRepository(
        DynamoDBClientAdapter(RecordingDynamoClient(), "test-table"),
        id_factory=lambda: next(identifiers),
        clock=lambda: datetime(2026, 9, 15, 10, 0, tzinfo=UTC),
    )
    active_user = {"value": UserContext(user_id="alice")}
    llm = DocumentLLM()
    app = FastAPI()
    app.include_router(presentation_routes.router)
    app.include_router(resume_routes.router)

    def override_dialogue():
        yield lambda mode: DynamoDBDialoguePersistence(repository, active_user["value"], mode)

    def override_owner():
        yield DynamoDBOwnerPersistence(repository, active_user["value"])

    app.dependency_overrides[dialogue_persistence_factory] = override_dialogue
    app.dependency_overrides[get_owner_persistence] = override_owner
    for module, engine_class in (
        (presentation_routes, presentation_routes.PresentationEngine),
        (resume_routes, resume_routes.ResumeInterviewEngine),
    ):
        original = engine_class.__init__
        monkeypatch.setattr(
            engine_class, "__init__",
            lambda self, db, llm=None, _original=original, _llm=llm: _original(self, db, llm=_llm),
        )

    async def transcribe(_audio, _filename):
        return LONG_SPEECH

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", transcribe)
    with TestClient(app) as client:
        yield client, repository, active_user, llm


def test_another_owner_cannot_present_against_or_read_your_deck(document_api):
    client, _repository, active_user, _llm = document_api
    upload = client.post(
        "/api/presentation/upload",
        files={"file": ("deck.pptx", _deck_bytes(), "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
    )
    assert upload.status_code == 200, upload.text
    artifact_id = str(upload.json()["artifact_id"])
    assert artifact_id.startswith("opaque-doc-")

    started = client.post("/api/presentation/start", json={"artifact_id": artifact_id, "mode": "full"})
    assert started.status_code == 200, started.text
    session_id = str(started.json()["session_id"])

    active_user["value"] = UserContext(user_id="bob")
    # Bob knows the exact artifact ID but still cannot read or use the deck.
    denied = client.post("/api/presentation/start", json={"artifact_id": artifact_id, "mode": "full"})
    assert denied.status_code == 404
    assert "Confidential" not in denied.text
    assert client.post(f"/api/presentation/{session_id}/qa/start").status_code == 404
    assert client.post(f"/api/presentation/{session_id}/finish").status_code == 404
    assert client.post(f"/api/presentation/{session_id}/abandon").status_code == 404
    assert client.post(
        "/api/presentation/message",
        files={"audio": ("rec.webm", b"x" * 2000, "audio/webm")},
        data={"session_id": session_id, "client_turn_id": "delivery-1"},
    ).status_code == 404


def test_presentation_flow_is_restart_safe_replay_safe_and_scored_once(document_api):
    client, repository, _active_user, llm = document_api
    upload = client.post(
        "/api/presentation/upload",
        files={"file": ("deck.pptx", _deck_bytes(), "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
    )
    artifact_id = str(upload.json()["artifact_id"])
    session_id = str(
        client.post("/api/presentation/start", json={"artifact_id": artifact_id, "mode": "full"}).json()["session_id"]
    )

    delivery = {
        "files": {"audio": ("rec.webm", b"x" * 2000, "audio/webm")},
        "data": {"session_id": session_id, "client_turn_id": "delivery-1"},
    }
    first = client.post("/api/presentation/message", **delivery)
    assert first.status_code == 200, first.text
    replay = client.post("/api/presentation/message", **delivery)
    assert replay.json()["replayed"] is True
    conflict = client.post(
        "/api/presentation/message",
        files={"audio": ("rec.webm", b"y" * 2000, "audio/webm")},
        data={"session_id": session_id, "client_turn_id": "delivery-1"},
    )
    assert conflict.status_code == 409

    # Q&A generation is idempotent, so a retry never re-asks a new question set.
    qa_first = client.post(f"/api/presentation/{session_id}/qa/start")
    qa_again = client.post(f"/api/presentation/{session_id}/qa/start")
    assert qa_first.status_code == qa_again.status_code == 200
    assert qa_first.json() == qa_again.json()

    answer = client.post(
        f"/api/presentation/{session_id}/qa/answer",
        files={"audio": ("rec.webm", b"z" * 2000, "audio/webm")},
        data={"client_turn_id": "qa-1"},
    )
    assert answer.status_code == 200, answer.text

    owner = UserContext(user_id="alice")
    state = repository.get_session_state(owner, session_id, consistent=True)["state"]
    assert state["qa_questions"]
    assert "transcript" not in state

    scored = client.post(f"/api/presentation/{session_id}/finish")
    replayed_report = client.post(f"/api/presentation/{session_id}/finish")
    assert scored.status_code == replayed_report.status_code == 200
    assert scored.json()["overall_score"] == 54
    assert replayed_report.json()["overall_score"] == 54
    assert llm.score_calls == 1
    assert repository.get_report(owner, session_id, consistent=True)["report"]["overall_score"] == 54
    assert repository.get_progress(owner, scope="mode", mode="presentation", consistent=True)["completed_sessions"] == 1


def test_another_owner_cannot_interview_against_or_read_your_resume(document_api):
    client, _repository, active_user, _llm = document_api
    upload = client.post(
        "/api/resume-interview/upload",
        files={"file": ("resume.txt", RESUME_BYTES, "text/plain")},
    )
    assert upload.status_code == 200, upload.text
    artifact_id = str(upload.json()["artifact_id"])
    session_id = str(
        client.post("/api/resume-interview/start", json={"artifact_id": artifact_id}).json()["session_id"]
    )

    active_user["value"] = UserContext(user_id="bob")
    denied = client.post("/api/resume-interview/start", json={"artifact_id": artifact_id})
    assert denied.status_code == 404
    assert "Jane Doe" not in denied.text
    assert client.post(f"/api/resume-interview/{session_id}/end").status_code == 404
    assert client.post(f"/api/resume-interview/{session_id}/abandon").status_code == 404
    assert client.post(
        "/api/resume-interview/message",
        files={"audio": ("rec.webm", b"x" * 2000, "audio/webm")},
        data={"session_id": session_id, "client_turn_id": "answer-1"},
    ).status_code == 404


def test_resume_interview_requires_full_phase_coverage_then_scores_once(document_api):
    client, repository, _active_user, llm = document_api
    artifact_id = str(
        client.post(
            "/api/resume-interview/upload",
            files={"file": ("resume.txt", RESUME_BYTES, "text/plain")},
        ).json()["artifact_id"]
    )
    session_id = str(
        client.post("/api/resume-interview/start", json={"artifact_id": artifact_id}).json()["session_id"]
    )

    # A report is refused until every assessed phase has been covered.
    assert client.post(f"/api/resume-interview/{session_id}/end").status_code == 422

    for index in range(10):
        answer = client.post(
            "/api/resume-interview/message",
            files={"audio": ("rec.webm", b"x" * 2000, "audio/webm")},
            data={"session_id": session_id, "client_turn_id": f"answer-{index + 1}"},
        )
        assert answer.status_code == 200, answer.text
    assert answer.json()["is_closing"] is True

    report = client.post(f"/api/resume-interview/{session_id}/end")
    replay = client.post(f"/api/resume-interview/{session_id}/end")
    assert report.status_code == replay.status_code == 200
    assert report.json()["overall_score"] == 57
    assert replay.json()["overall_score"] == 57
    assert llm.score_calls == 1
    owner = UserContext(user_id="alice")
    assert repository.get_progress(owner, scope="mode", mode="resume_interview", consistent=True)["completed_sessions"] == 1
    assert "[resume_interview]" in " ".join(repository.get_profile(owner, consistent=True)["weaknesses"])


def test_resume_interview_survives_restart_between_answers(document_api):
    client, repository, _active_user, _llm = document_api
    artifact_id = str(
        client.post(
            "/api/resume-interview/upload",
            files={"file": ("resume.txt", RESUME_BYTES, "text/plain")},
        ).json()["artifact_id"]
    )
    session_id = str(
        client.post("/api/resume-interview/start", json={"artifact_id": artifact_id}).json()["session_id"]
    )
    for index in range(3):
        assert client.post(
            "/api/resume-interview/message",
            files={"audio": ("rec.webm", b"x" * 2000, "audio/webm")},
            data={"session_id": session_id, "client_turn_id": f"answer-{index + 1}"},
        ).status_code == 200

    owner = UserContext(user_id="alice")
    state = repository.get_session_state(owner, session_id, consistent=True)["state"]
    # Phase progress and the model context are durable, not process-local.
    assert state["phase_index"] >= 1
    assert state["context_messages"]
    assert state["resume_text"].startswith("Jane Doe")
    turns = repository.list_session_turns(owner, session_id).items
    assert len(turns) == 3
