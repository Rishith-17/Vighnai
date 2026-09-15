"""Focused contract tests for the durable Honsla rehearsal API."""

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import main
from app.database import Base
from app.honsla_persistence import SQLHonslaPersistence, get_honsla_persistence
from app.routes import honsla as honsla_route


@pytest.fixture()
def client(monkeypatch):
    seen_codes: list[str] = []

    async def fake_transcribe(audio_bytes, filename, language_code="en-IN"):
        seen_codes.append(language_code)
        sentence = "यह एक स्पष्ट अभ्यास है जिसमें मैं अपने कार्यक्रम का आत्मविश्वास से स्वागत करता हूं।"
        return " ".join([sentence] * 24)

    async def fake_generate(self, *, language, brief):
        return {
            "script": f"{brief.event_title}: rehearsable script",
            "delivery_tips": ["Pause before each key announcement."],
            "outline": {"opening": "Welcome", "body": "Program", "closing": "Thank you"},
            "provider": language.text_provider,
            "report_language": language.id,
        }

    async def fake_report(self, *, language, stage_format, practice_path, transcript, script, metrics, pronunciation_evidence):
        return {
            "summary": "A focused practice take.",
            "strengths": ["Clear opening"],
            "delivery_feedback": ["Keep the same steady pace."],
            "improvement_guidance": ["Pause after the welcome.", "Stress names clearly.", "End with one closing line."],
            "stage_format_feedback": ["Introduce the event purpose before the agenda."],
            "stronger_lines": [],
            "category_scores": {"structure": 70.0, "clarity": 72.0, "delivery": 68.0, "engagement": 65.0},
            "confidence_note": "Look ahead and finish each sentence.",
            "provider": language.text_provider,
            "report_language": language.id,
        }

    monkeypatch.setattr(honsla_route, "transcribe_audio", fake_transcribe)
    monkeypatch.setattr(honsla_route.HonslaTextService, "generate_script", fake_generate)
    monkeypatch.setattr(honsla_route.HonslaTextService, "evaluate_report", fake_report)
    monkeypatch.setattr(honsla_route, "assess_audio", lambda *_args, **_kwargs: {"status": "unavailable"})

    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(test_engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    def override_persistence():
        db = TestingSession()
        try:
            yield SQLHonslaPersistence(db)
        finally:
            db.close()

    main.app.dependency_overrides[get_honsla_persistence] = override_persistence
    test_client = TestClient(main.app)
    test_client.honsla_seen_codes = seen_codes  # type: ignore[attr-defined]
    try:
        yield test_client
    finally:
        main.app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=test_engine)
        test_engine.dispose()


def test_honsla_routes_indian_generation_recording_replay_and_report(client):
    start = client.post("/api/honsla/start", json={
        "stage_format": "anchoring",
        "selected_language": "hindi",
        "practice_path": "generate_script",
    })
    assert start.status_code == 200, start.text
    assert start.json()["rehearsal_phase"] == "script_review"
    session_id = start.json()["session_id"]

    generated = client.post(f"/api/honsla/{session_id}/generate-script", json={
        "client_operation_id": "script-1",
        "event_title": "College Fest",
        "audience": "Students",
        "occasion": "Annual cultural festival",
        "desired_duration_minutes": 3,
        "tone": "energetic",
        "required_details": "Welcome the chief guest",
        "guests": [{"name": "Dr. Meera Shah", "title_or_honorific": "Chief Guest", "introduction_note": "Award-winning author"}],
        "speaker_assignments": [
            {"speaker_name": "Aarav", "speaking_role": "Opening host", "responsibility": "Welcome and guest introduction"},
            {"speaker_name": "Diya", "speaking_role": "Co-host", "responsibility": "Agenda and vote of thanks"},
        ],
    })
    assert generated.status_code == 200, generated.text
    assert generated.json()["provider"] == "sarvam"
    assert generated.json()["generated_script"]

    review_state = client.get(f"/api/honsla/{session_id}/state")
    assert review_state.status_code == 200, review_state.text
    assert review_state.json()["rehearsal_phase"] == "script_review"
    assert review_state.json()["event_brief"]["guests"][0]["name"] == "Dr. Meera Shah"
    assert review_state.json()["event_brief"]["speaker_assignments"][1]["speaker_name"] == "Diya"

    files = {"audio": ("take.webm", b"x" * 3200, "audio/webm")}
    data = {"session_id": str(session_id), "client_section_id": "take-before-enter"}
    premature_recording = client.post("/api/honsla/message", files=files, data=data)
    assert premature_recording.status_code == 409, premature_recording.text

    entered = client.post(f"/api/honsla/{session_id}/enter-practice")
    assert entered.status_code == 200, entered.text
    assert entered.json()["rehearsal_phase"] == "practice_workspace"

    saved_edit = client.post(f"/api/honsla/{session_id}/script", json={"text": "Aarav: welcome.\nDiya: thank everyone."})
    assert saved_edit.status_code == 200, saved_edit.text
    assert saved_edit.json()["source"] == "generated_script"

    data = {"session_id": str(session_id), "client_section_id": "take-1"}
    recorded = client.post("/api/honsla/message", files=files, data=data)
    assert recorded.status_code == 200, recorded.text
    assert recorded.json()["recorded"] is True
    assert recorded.json()["pronunciation_evidence"]["status"] == "unsupported"
    assert client.honsla_seen_codes == ["hi-IN"]  # type: ignore[attr-defined]

    replay = client.post("/api/honsla/message", files=files, data=data)
    assert replay.status_code == 200, replay.text
    assert replay.json()["replayed"] is True
    assert client.honsla_seen_codes == ["hi-IN"]  # type: ignore[attr-defined]

    report = client.post(f"/api/honsla/{session_id}/finish")
    assert report.status_code == 200, report.text
    assert report.json()["provider_status"]["provider"] == "sarvam"
    assert report.json()["pronunciation_evidence"]["status"] == "unsupported"

    repeat_report = client.post(f"/api/honsla/{session_id}/finish")
    assert repeat_report.status_code == 200, repeat_report.text
    assert repeat_report.json()["replayed"] is True


def test_honsla_english_uses_sarvam_stt_and_bedrock_text_route(client):
    start = client.post("/api/honsla/start", json={
        "stage_format": "speech",
        "selected_language": "english",
        "practice_path": "own_script",
    })
    assert start.status_code == 200
    assert start.json()["rehearsal_phase"] == "practice_workspace"
    session_id = start.json()["session_id"]
    saved = client.post(f"/api/honsla/{session_id}/script", json={"text": "Welcome everyone to our annual event."})
    assert saved.status_code == 200, saved.text

    recorded = client.post(
        "/api/honsla/message",
        files={"audio": ("take.webm", b"y" * 3200, "audio/webm")},
        data={"session_id": str(session_id), "client_section_id": "english-take-1"},
    )
    assert recorded.status_code == 200, recorded.text
    assert client.honsla_seen_codes == ["en-IN"]  # type: ignore[attr-defined]

    report = client.post(f"/api/honsla/{session_id}/finish")
    assert report.status_code == 200, report.text
    assert report.json()["provider_status"]["provider"] == "bedrock"


def test_honsla_rejects_unknown_language_before_session_creation(client):
    response = client.post("/api/honsla/start", json={
        "stage_format": "speech",
        "selected_language": "french",
        "practice_path": "direct_speaking",
    })
    assert response.status_code == 422
    assert "language" in response.json()["detail"].lower()
