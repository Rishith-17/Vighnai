"""Phase 1 durability, recovery, capability, and replay coverage for Tark."""

from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.tark_persistence import SQLTarkPersistence, get_tark_persistence
from app.models import Session, SkillScore, StrictReport, TarkSessionState, TarkTurn
from app.routes import project_defense as tark_routes
from tests._evidence import LONG_SPEECH


PROJECT = {
    "title": "PayFlow",
    "problem": "Slow payment settlement for small businesses",
    "solution": "An event-driven settlement API",
    "tech": "Python, Postgres, and a queue",
    "role": "I led the API and data model",
    "results": "Settlement latency improved by 40%",
    "notes": "We still need broader load testing",
}


class TarkLLM:
    def __init__(self):
        self.question_calls = 0
        self.score_calls = 0

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        if "Generate" in prompt and "questions" in prompt:
            self.question_calls += 1
            return json.dumps({"questions": ["Why this architecture?", "How would it scale?"]})
        if "next line to say" in (system_prompt or "").lower():
            return "What concrete metric would prove that design decision worked?"
        self.score_calls += 1
        return json.dumps({
            "category_scores": {
                "understanding_depth": 62,
                "defense_of_decisions": 60,
                "technical_credibility": 58,
                "clarity": 66,
                "handling_pressure": 57,
            },
            "overall_score": 61,
            "poke_holes": ["Load testing is incomplete"],
            "top_actions": ["Quantify scale limits", "Explain trade-offs", "Practice concise evidence"],
            "strengths": ["Clear project context"],
            "confidence_note": "Lead with the decision and support it with evidence.",
            "summary": "A credible defense with important validation work remaining.",
        })


@pytest.fixture()
def tark_api(monkeypatch):
    sql_engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(sql_engine)
    SessionFactory = sessionmaker(bind=sql_engine)
    app = FastAPI()
    app.include_router(tark_routes.router)

    def override_db():
        with SessionFactory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db

    def override_tark_persistence():
        with SessionFactory() as db:
            yield SQLTarkPersistence(db)

    app.dependency_overrides[get_tark_persistence] = override_tark_persistence
    llm = TarkLLM()
    original_init = tark_routes.ProjectDefenseEngine.__init__
    monkeypatch.setattr(
        tark_routes.ProjectDefenseEngine,
        "__init__",
        lambda self, db, llm=None: original_init(self, db, llm=llm or globals_llm),
    )
    # Bind through a local name after the patch closure is created so every
    # rehydrated engine uses the same deterministic fake model.
    globals_llm = llm
    tark_routes._active_engines.clear()
    try:
        with TestClient(app) as client:
            yield client, SessionFactory, llm
    finally:
        tark_routes._active_engines.clear()
        Base.metadata.drop_all(sql_engine)
        sql_engine.dispose()


def _start(client):
    response = client.post("/api/project-defense/start", json={
        "project": PROJECT,
        "panel_type": "technical",
        "intensity": 4,
    })
    assert response.status_code == 200, response.text
    payload = response.json()
    return payload, {"X-Session-Capability": f"{payload['access_token']}"}


def _speech_request(session_id, token, turn_id, body=b"same-audio"):
    return {
        "data": {
            "session_id": str(session_id),
            "client_turn_id": turn_id,
            "access_token": token,
        },
        "files": {"audio": ("clip.webm", body, "audio/webm")},
    }


def test_tark_schema_and_recovery_are_isolated_and_durable(tark_api):
    client, SessionFactory, _llm = tark_api
    started, headers = _start(client)
    session_id = started["session_id"]

    with SessionFactory() as db:
        assert db.query(Session).filter_by(id=session_id, session_type="project_defense").count() == 1
        state = db.query(TarkSessionState).filter_by(session_id=session_id).one()
        assert state.schema_version == 1
        assert state.coverage["project_problem_understanding"]["status"] == "UNKNOWN"
        assert state.defense_maturity["honesty_about_unknowns"] == "UNKNOWN"
        assert state.access_token_hash != started["access_token"]

    tark_routes._active_engines.clear()
    recovered = client.get(f"/api/project-defense/{session_id}/state", headers=headers)
    assert recovered.status_code == 200, recovered.text
    state = recovered.json()
    assert state["phase"] == "presentation"
    assert state["status"] == "active"
    assert state["transcript"][0]["text"] == started["opening_message"]
    serialized = json.dumps(state)
    assert PROJECT["problem"] not in serialized
    assert started["access_token"] not in serialized
    assert "coverage" not in state and "defense_maturity" not in state
    with SessionFactory() as db:
        assert db.query(Session).count() == 1


def test_tark_capability_protects_routes_and_public_state_is_redacted(tark_api):
    client, _SessionFactory, _llm = tark_api
    started, headers = _start(client)
    other, _other_headers = _start(client)
    session_id = started["session_id"]

    assert client.get(f"/api/project-defense/{session_id}/state").status_code == 403
    assert client.post(f"/api/project-defense/{session_id}/grill/start").status_code == 403
    assert client.post(f"/api/project-defense/{session_id}/finish").status_code == 403
    assert client.post(f"/api/project-defense/{session_id}/abandon").status_code == 403
    assert client.post(
        "/api/project-defense/message",
        data={"session_id": str(session_id), "client_turn_id": "denied-turn"},
        files={"audio": ("clip.webm", b"audio", "audio/webm")},
    ).status_code == 403
    assert client.get(
        f"/api/project-defense/{session_id}/state",
        headers={"X-Session-Capability": f"{other['access_token']}"},
    ).status_code == 403
    assert client.get("/api/project-defense/999999/state", headers=headers).status_code == 404

    public = client.get(f"/api/project-defense/{session_id}/state", headers=headers)
    assert public.status_code == 200
    assert set(public.json()) == {
        "session_id", "status", "phase", "panel_type", "intensity", "project_title",
        "turn_count", "grill", "transcript",
    }


def test_tark_audio_validation_silence_replay_and_restart_recovery(tark_api, monkeypatch):
    client, SessionFactory, _llm = tark_api
    started, headers = _start(client)
    session_id, token = started["session_id"], started["access_token"]
    calls = {"count": 0}

    async def transcribe(_audio, _filename):
        calls["count"] += 1
        return LONG_SPEECH

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", transcribe)
    monkeypatch.setattr(tark_routes.settings, "tark_max_audio_bytes", 8)
    invalid = _speech_request(session_id, token, "upload-check", b"123456789")
    assert client.post("/api/project-defense/message", **invalid).status_code == 413
    wrong_type = _speech_request(session_id, token, "upload-check", b"1234")
    wrong_type["files"] = {"audio": ("clip.webm", b"1234", "audio/mpeg")}
    assert client.post("/api/project-defense/message", **wrong_type).status_code == 400
    assert calls["count"] == 0

    monkeypatch.setattr(tark_routes.settings, "tark_max_audio_bytes", 25 * 1024 * 1024)
    async def silent_transcribe(_audio, _filename):
        return "..."

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", silent_transcribe)
    silent = client.post(
        "/api/project-defense/message",
        **_speech_request(session_id, token, "silent-turn", b"silence"),
    )
    assert silent.status_code == 200
    assert silent.json() == {"user_text": "", "response_text": "", "audio_base64": "", "recorded": False}
    after_silence = client.get(f"/api/project-defense/{session_id}/state", headers=headers).json()
    assert after_silence["turn_count"] == 0 and len(after_silence["transcript"]) == 1

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", transcribe)
    request = _speech_request(session_id, token, "stable-turn", b"stable-audio")
    first = client.post("/api/project-defense/message", **request)
    second = client.post("/api/project-defense/message", **request)
    assert first.status_code == second.status_code == 200
    assert first.json()["user_text"] == second.json()["user_text"] == LONG_SPEECH
    assert second.json()["replayed"] is True
    assert calls["count"] == 1
    conflicting = _speech_request(session_id, token, "stable-turn", b"different-audio")
    assert client.post("/api/project-defense/message", **conflicting).status_code == 409

    tark_routes._active_engines.clear()
    replay_after_restart = client.post("/api/project-defense/message", **request)
    assert replay_after_restart.status_code == 200
    assert replay_after_restart.json()["replayed"] is True
    assert calls["count"] == 1
    with SessionFactory() as db:
        turn = db.query(TarkTurn).filter_by(
            session_id=session_id, client_turn_id="tark:presentation:stable-turn"
        ).one()
        assert turn.status == "completed" and turn.attempt_count == 1


def test_tark_grill_phase_persists_and_start_is_idempotent(tark_api, monkeypatch):
    client, _SessionFactory, llm = tark_api
    started, headers = _start(client)
    session_id, token = started["session_id"], started["access_token"]

    async def transcribe(_audio, _filename):
        return "I built the API, selected the queue after comparing failure modes, and measured latency."

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", transcribe)
    presentation = client.post(
        "/api/project-defense/message",
        **_speech_request(session_id, token, "presentation-1"),
    )
    assert presentation.status_code == 200
    first = client.post(f"/api/project-defense/{session_id}/grill/start", headers=headers)
    second = client.post(f"/api/project-defense/{session_id}/grill/start", headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert llm.question_calls == 0  # Phase 2 question selection is code-owned.

    tark_routes._active_engines.clear()
    recovered = client.get(f"/api/project-defense/{session_id}/state", headers=headers).json()
    assert recovered["phase"] == "panel_review"
    assert recovered["grill"]["question"] == first.json()["question"]
    answer = client.post(
        f"/api/project-defense/{session_id}/grill/answer",
        data={"client_turn_id": "answer-1", "access_token": token},
        files={"audio": ("answer.webm", b"answer", "audio/webm")},
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["user_text"]


def test_tark_finish_replays_atomically_and_abandon_is_unreportable(tark_api, monkeypatch):
    client, SessionFactory, llm = tark_api
    started, headers = _start(client)
    session_id, token = started["session_id"], started["access_token"]

    async def transcribe(_audio, _filename):
        return LONG_SPEECH

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", transcribe)
    assert client.post(
        "/api/project-defense/message",
        **_speech_request(session_id, token, "presentation-for-report"),
    ).status_code == 200
    started_grill = client.post(f"/api/project-defense/{session_id}/grill/start", headers=headers)
    assert started_grill.status_code == 200, started_grill.text
    grill_complete = False
    for index in range(11):
        answer = client.post(
            f"/api/project-defense/{session_id}/grill/answer",
            data={"client_turn_id": f"finish-answer-{index + 1}", "access_token": token},
            files={"audio": ("answer.webm", b"answer", "audio/webm")},
        )
        assert answer.status_code == 200, answer.text
        grill_complete = bool(answer.json().get("grill_complete"))
        if grill_complete:
            break
    assert grill_complete is True
    first = client.post(f"/api/project-defense/{session_id}/finish", headers=headers)
    second = client.post(f"/api/project-defense/{session_id}/finish", headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["mode"] == "project_defense"
    assert llm.score_calls == 1
    with SessionFactory() as db:
        assert db.query(StrictReport).filter_by(session_id=session_id).count() == 1
        assert db.query(SkillScore).filter_by(session_id=session_id).count() == 6
        assert db.query(Session).filter_by(id=session_id).one().status == "completed"

    abandoned, abandon_headers = _start(client)
    abandoned_id = abandoned["session_id"]
    first_abandon = client.post(f"/api/project-defense/{abandoned_id}/abandon", headers=abandon_headers)
    second_abandon = client.post(f"/api/project-defense/{abandoned_id}/abandon", headers=abandon_headers)
    assert first_abandon.status_code == second_abandon.status_code == 200
    assert first_abandon.json() == second_abandon.json() == {
        "session_id": abandoned_id, "status": "abandoned", "report": None,
    }
    assert client.post(f"/api/project-defense/{abandoned_id}/finish", headers=abandon_headers).status_code == 409
    # The legacy cross-owner session endpoint no longer exists at all.
    assert client.post(f"/api/session/{abandoned_id}/end").status_code == 404
    with SessionFactory() as db:
        assert db.query(StrictReport).filter_by(session_id=abandoned_id).count() == 0
