"""Focused owner-scoped DynamoDB persistence coverage for Honsla."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.auth import UserContext
from app.dynamodb_client import DynamoDBClientAdapter
from app.dynamodb_repository import DynamoDBRepository
from app.honsla_persistence import (
    CLAIM_WAIT_SECONDS,
    DynamoDBHonslaPersistence,
    HonslaPersistenceError,
    get_honsla_persistence,
)
from app.routes import honsla as routes
from app.speech_analysis import SpeechMetrics
from tests._evidence import LONG_SPEECH
from tests.test_dynamodb_repository import RecordingDynamoClient


class FakeText:
    generate_calls = 0
    report_calls = 0

    def __init__(self, *args, **kwargs):
        pass

    async def generate_script(self, *, language, brief):
        type(self).generate_calls += 1
        return {
            "script": f"{brief.event_title}: a bounded rehearsal script",
            "delivery_tips": ["Pause after the welcome."],
            "outline": {"opening": "Welcome", "body": "Program", "closing": "Thanks"},
            "provider": language.text_provider,
            "report_language": language.id,
        }

    async def evaluate_report(self, *, language, **kwargs):
        type(self).report_calls += 1
        return {
            "summary": "A grounded rehearsal.",
            "strengths": ["Clear opening"],
            "delivery_feedback": ["Keep a steady pace"],
            "improvement_guidance": ["Pause after key lines", "Stress names", "Close deliberately"],
            "stage_format_feedback": ["State the purpose early"],
            "stronger_lines": [],
            "category_scores": {"structure": 70.0, "clarity": 72.0, "delivery": 68.0, "engagement": 66.0},
            "confidence_note": "Finish each sentence.",
            "provider": language.text_provider,
            "report_language": language.id,
        }


def _repository() -> DynamoDBRepository:
    identifiers = iter(f"opaque-honsla-{index}" for index in range(2000))
    return DynamoDBRepository(
        DynamoDBClientAdapter(RecordingDynamoClient(), "test-table"),
        id_factory=lambda: next(identifiers),
        clock=lambda: datetime(2026, 9, 16, 10, 0, tzinfo=UTC),
    )


@pytest.fixture()
def dynamo_api(monkeypatch):
    repository = _repository()
    active_user = {"value": UserContext(user_id="alice")}
    app = FastAPI()
    app.include_router(routes.router)

    def persistence_override():
        yield DynamoDBHonslaPersistence(repository, active_user["value"])

    app.dependency_overrides[get_honsla_persistence] = persistence_override
    FakeText.generate_calls = FakeText.report_calls = 0
    monkeypatch.setattr(routes, "HonslaTextService", FakeText)
    monkeypatch.setattr(routes, "analyze_audio", lambda *_args, **_kwargs: SpeechMetrics(
        duration_seconds=125, word_count=230, words_per_minute=110.4,
        pace_verdict="good", filler_count=2,
    ))
    monkeypatch.setattr(routes, "assess_audio", lambda *_args, **_kwargs: {
        "status": "available", "PronScore": 82, "pronunciation_score": 82,
    })

    async def transcribe(*_args, **_kwargs):
        return LONG_SPEECH

    monkeypatch.setattr(routes, "transcribe_audio", transcribe)
    with TestClient(app, raise_server_exceptions=True) as client:
        yield client, repository, active_user


def _start(client: TestClient, *, path: str = "own_script", language: str = "english") -> str:
    response = client.post("/api/honsla/start", json={
        "stage_format": "speech", "selected_language": language, "practice_path": path,
    })
    assert response.status_code == 200, response.text
    return str(response.json()["session_id"])


def _record(client: TestClient, session_id: str, section_id: str = "take-1", audio: bytes = b"voice"):
    return client.post(
        "/api/honsla/message",
        data={"session_id": session_id, "client_section_id": section_id},
        files={"audio": ("take.webm", audio, "audio/webm")},
    )


def test_owner_isolation_opaque_ids_and_restart_reconstruction(dynamo_api):
    client, repository, active_user = dynamo_api
    session_id = _start(client)
    assert session_id.startswith("opaque-honsla-")
    saved = client.post(f"/api/honsla/{session_id}/script", json={"text": "Welcome everyone", "client_operation_id": "save-1"})
    assert saved.status_code == 200
    recorded = _record(client, session_id)
    assert recorded.status_code == 200, recorded.text

    persistence = DynamoDBHonslaPersistence(repository, UserContext(user_id="alice"))
    recovered = persistence.load(session_id)
    assert recovered.transcript[0]["text"] == LONG_SPEECH
    assert recovered.sections[0]["client_section_id"] == "take-1"
    state_record = repository.get_session_state(persistence.user, session_id, consistent=True)
    assert "transcript" not in state_record["state"]

    active_user["value"] = UserContext(user_id="bob")
    assert client.get(f"/api/honsla/{session_id}/state").status_code == 404
    assert _record(client, session_id).status_code == 404
    assert client.post(f"/api/honsla/{session_id}/finish").status_code == 404
    assert client.get("/api/honsla/missing/state").status_code == 404


def test_all_mutations_are_serialized_replayed_and_hash_bound(dynamo_api, monkeypatch):
    client, repository, _active_user = dynamo_api
    session_id = _start(client)
    persistence = DynamoDBHonslaPersistence(repository, UserContext(user_id="alice"))
    first = persistence._claim(session_id, "one", "honsla.script.save.v1", "hash-one")
    monkeypatch.setattr("app.honsla_persistence.CLAIM_WAIT_SECONDS", 0.0)
    with pytest.raises(HonslaPersistenceError, match="processing"):
        persistence._claim(session_id, "two", "honsla.phase.v1", "hash-two")
    persistence._release(session_id, first)

    body = {"text": "A stable script", "client_operation_id": "stable-save"}
    initial = client.post(f"/api/honsla/{session_id}/script", json=body)
    replay = client.post(f"/api/honsla/{session_id}/script", json=body)
    conflict = client.post(f"/api/honsla/{session_id}/script", json={**body, "text": "Different"})
    assert initial.status_code == replay.status_code == 200
    assert replay.json()["replayed"] is True
    assert conflict.status_code == 409


def test_script_generation_checkpoint_and_phase_restart(dynamo_api, monkeypatch):
    client, repository, _active_user = dynamo_api
    session_id = _start(client, path="generate_script", language="hindi")
    original = repository.complete_session_operation
    failure = {"remaining": 1}

    def fail_once(*args, **kwargs):
        if failure["remaining"]:
            failure["remaining"] -= 1
            raise RuntimeError("after script checkpoint")
        return original(*args, **kwargs)

    monkeypatch.setattr(repository, "complete_session_operation", fail_once)
    request = {
        "client_operation_id": "generate-1", "event_title": "College Fest",
        "audience": "Students", "occasion": "Annual day", "desired_duration_minutes": 3,
        "tone": "warm", "required_details": "Welcome everyone", "guests": [], "speaker_assignments": [],
    }
    assert client.post(f"/api/honsla/{session_id}/generate-script", json=request).status_code == 503
    completed = client.post(f"/api/honsla/{session_id}/generate-script", json=request)
    assert completed.status_code == 200, completed.text
    assert FakeText.generate_calls == 1
    entered = client.post(f"/api/honsla/{session_id}/enter-practice?client_operation_id=enter-1")
    reviewed = client.post(f"/api/honsla/{session_id}/return-to-review?client_operation_id=review-1")
    assert entered.json()["rehearsal_phase"] == "practice_workspace"
    assert reviewed.json()["rehearsal_phase"] == "script_review"
    assert client.post(f"/api/honsla/{session_id}/enter-practice?client_operation_id=enter-2").status_code == 200


def test_stt_analysis_and_provider_evidence_checkpoint_independently(dynamo_api, monkeypatch):
    client, repository, _active_user = dynamo_api
    session_id = _start(client)
    calls = {"stt": 0, "local": 0, "azure": 0}

    async def stt(*_args, **_kwargs):
        calls["stt"] += 1
        return LONG_SPEECH

    def local(*_args, **_kwargs):
        calls["local"] += 1
        return SpeechMetrics(duration_seconds=125, word_count=230)

    def azure(*_args, **_kwargs):
        calls["azure"] += 1
        if calls["azure"] == 1:
            raise RuntimeError("after local checkpoint")
        return {"status": "unavailable"}

    monkeypatch.setattr(routes, "transcribe_audio", stt)
    monkeypatch.setattr(routes, "analyze_audio", local)
    monkeypatch.setattr(routes, "assess_audio", azure)
    assert _record(client, session_id).status_code == 503
    assert _record(client, session_id).status_code == 200
    assert calls == {"stt": 1, "local": 1, "azure": 2}

    second = _start(client)
    calls.update({"stt": 0, "local": 0, "azure": 0})
    monkeypatch.setattr(routes, "assess_audio", lambda *_args, **_kwargs: calls.__setitem__("azure", calls["azure"] + 1) or {"status": "unavailable"})
    original = repository.complete_session_section
    failure = {"remaining": 1}

    def fail_once(*args, **kwargs):
        if failure["remaining"]:
            failure["remaining"] -= 1
            raise RuntimeError("after all provider checkpoints")
        return original(*args, **kwargs)

    monkeypatch.setattr(repository, "complete_session_section", fail_once)
    assert _record(client, second).status_code == 503
    assert _record(client, second).status_code == 200
    assert calls == {"stt": 1, "local": 1, "azure": 1}


def test_size_limits_reject_without_truncating(dynamo_api, monkeypatch):
    client, repository, _active_user = dynamo_api
    session_id = _start(client)
    oversized = "🙂" * 4_001
    response = client.post(f"/api/honsla/{session_id}/script", json={"text": oversized, "client_operation_id": "big"})
    assert response.status_code == 413
    assert repository.get_session_state(UserContext(user_id="alice"), session_id, consistent=True)["state"]["own_script"] == ""

    async def too_long(*_args, **_kwargs):
        return "x" * 20_001

    monkeypatch.setattr(routes, "transcribe_audio", too_long)
    section = _record(client, session_id, section_id="too-large")
    assert section.status_code == 422
    assert repository.list_session_sections(UserContext(user_id="alice"), session_id).items == ()

    generated_id = _start(client, path="generate_script")

    async def huge_generate(self, *, language, brief):
        return {"script": "界" * 6_000, "delivery_tips": [], "outline": {}, "provider": "bedrock", "report_language": "english"}

    monkeypatch.setattr(FakeText, "generate_script", huge_generate)
    generated = client.post(f"/api/honsla/{generated_id}/generate-script", json={
        "client_operation_id": "huge", "event_title": "Event", "guests": [], "speaker_assignments": [],
    })
    assert generated.status_code == 422


def test_checkpointed_finalization_is_exactly_once_with_retention(dynamo_api, monkeypatch):
    client, repository, _active_user = dynamo_api
    session_id = _start(client)
    assert _record(client, session_id).status_code == 200
    original = repository.finalize_claimed_session
    failure = {"remaining": 1}

    def fail_once(*args, **kwargs):
        if failure["remaining"]:
            failure["remaining"] -= 1
            raise RuntimeError("final transaction failure")
        return original(*args, **kwargs)

    monkeypatch.setattr(repository, "finalize_claimed_session", fail_once)
    assert client.post(f"/api/honsla/{session_id}/finish").status_code == 503
    report = client.post(f"/api/honsla/{session_id}/finish")
    replay = client.post(f"/api/honsla/{session_id}/finish")
    assert report.status_code == replay.status_code == 200
    assert replay.json()["replayed"] is True
    assert FakeText.report_calls == 1
    owner = UserContext(user_id="alice")
    assert repository.get_progress(owner, scope="mode", mode="honsla_rehearsal", consistent=True)["completed_sessions"] == 1
    assert repository.get_progress(owner, scope="overall", consistent=True)["completed_sessions"] == 1
    assert len(repository.get_profile(owner, consistent=True)["weaknesses"]) == 3
    state = repository.get_session_state(owner, session_id, consistent=True)["state"]
    section = repository.list_session_sections(owner, session_id).items[0]["section"]
    durable_report = repository.get_report(owner, session_id, consistent=True)["report"]
    assert state["retention_expires_epoch"] > 0
    assert section["retention_expires_epoch"] == state["retention_expires_epoch"]
    assert durable_report["retention_expires_epoch"] == state["retention_expires_epoch"]


def test_abandon_is_owner_scoped_idempotent_and_blocks_recovery(dynamo_api):
    client, _repository, active_user = dynamo_api
    session_id = _start(client)
    first = client.post(f"/api/honsla/{session_id}/abandon")
    second = client.post(f"/api/honsla/{session_id}/abandon")
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json() == {"session_id": session_id, "status": "abandoned", "report": None}
    active_user["value"] = UserContext(user_id="bob")
    assert client.post(f"/api/honsla/{session_id}/abandon").status_code == 404


def test_dynamodb_resolver_never_opens_sqlite(monkeypatch):
    repository = _repository()
    app = FastAPI()
    app.state.dynamodb_repository = repository
    request = Request({
        "type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b"",
        "server": ("test", 80), "client": ("test", 1), "scheme": "http", "app": app,
        "state": {"current_user": UserContext(user_id="alice")},
    })
    monkeypatch.setattr("app.config.settings.persistence_backend", "dynamodb")
    monkeypatch.setattr("app.database.SessionLocal", lambda: (_ for _ in ()).throw(AssertionError("SQLite opened")))
    resolver = get_honsla_persistence(request)
    assert isinstance(next(resolver), DynamoDBHonslaPersistence)
    with pytest.raises(StopIteration):
        next(resolver)
