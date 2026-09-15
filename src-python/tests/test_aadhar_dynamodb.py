from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.aadhar_persistence import (
    AadharPersistenceError,
    DynamoDBAadharPersistence,
    get_aadhar_persistence,
)
from app.auth import UserContext
from app.azure_pronunciation import unavailable_pronunciation
from app.dynamodb_client import DynamoDBClientAdapter
from app.dynamodb_repository import DynamoDBRepository
from app.routes import fundamentals as routes
from app.speech_analysis import SpeechMetrics
from tests._evidence import LONG_SPEECH
from tests.test_dynamodb_repository import RecordingDynamoClient


class FundamentalsDynamoLLM:
    def __init__(self) -> None:
        self.calls = 0

    def single_prompt(self, *_args, **_kwargs):
        self.calls += 1
        return json.dumps({
            "category_scores": {
                "grammar": 70, "pronunciation": None, "pace": 72,
                "fluency": 74, "vocabulary": 76, "clarity": 78,
            },
            "overall_score": 74,
            "top_actions": ["Use more precise transitions"],
            "strengths": ["Clear structure"],
            "confidence_note": "Keep speaking steadily.",
            "summary": "A grounded assessment.",
            "corrected_examples": [],
            "communication_dimensions": {},
            "vocabulary_recommendations": [],
        })


def _repository() -> DynamoDBRepository:
    identifiers = iter(f"opaque-aadhar-{index}" for index in range(1000))
    return DynamoDBRepository(
        DynamoDBClientAdapter(RecordingDynamoClient(), "test-table"),
        id_factory=lambda: next(identifiers),
        clock=lambda: datetime(2026, 9, 15, 10, 0, tzinfo=UTC),
    )


@pytest.fixture()
def dynamo_api(monkeypatch):
    repository = _repository()
    active_user = {"value": UserContext(user_id="alice")}
    app = FastAPI()
    app.include_router(routes.router)

    def persistence_override():
        yield DynamoDBAadharPersistence(repository, active_user["value"])

    app.dependency_overrides[get_aadhar_persistence] = persistence_override
    routes._active_engines.clear()
    monkeypatch.setattr(routes, "analyze_audio", lambda *_args, **_kwargs: SpeechMetrics(
        duration_seconds=125, word_count=230, words_per_minute=110.4, pace_verdict="good"
    ))
    monkeypatch.setattr(routes, "assess_audio", lambda *_args, **_kwargs: {
        "status": "available", "Accuracy": 80, "Fluency": 82, "Prosody": 84,
        "PronScore": 86, "azure_recognition_text": "azure evidence",
        "assessed_word_count": 220, "assessed_phoneme_count": 900,
        "assessed_duration_seconds": 124, "difficult_words": [],
        "locale": "en-US", "provider": "azure_speech",
    })

    async def transcribe(_audio, _filename):
        return LONG_SPEECH

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", transcribe)
    try:
        with TestClient(app) as client:
            yield client, repository, active_user
    finally:
        routes._active_engines.clear()


def _start(client: TestClient) -> str:
    response = client.post("/api/fundamentals/start")
    assert response.status_code == 200, response.text
    return str(response.json()["session_id"])


def _speech(client: TestClient, session_id: str, section_id: str = "stable-section", body: bytes = b"voice"):
    return client.post(
        "/api/fundamentals/message",
        data={"session_id": session_id, "client_section_id": section_id},
        files={"audio": ("clip.webm", body, "audio/webm")},
    )


def test_opaque_owner_session_lookup_is_indistinguishable(dynamo_api):
    client, _repository, active_user = dynamo_api
    session_id = _start(client)
    assert session_id.startswith("opaque-aadhar-")
    assert client.get(f"/api/fundamentals/{session_id}/state").status_code == 200

    active_user["value"] = UserContext(user_id="bob")
    assert client.get(f"/api/fundamentals/{session_id}/state").status_code == 404
    assert _speech(client, session_id).status_code == 404
    assert client.post(f"/api/fundamentals/{session_id}/finish").status_code == 404
    assert client.get("/api/fundamentals/missing-session/state").status_code == 404


def test_restart_replay_hash_conflict_and_section_reconstruction(dynamo_api, monkeypatch):
    client, repository, _active_user = dynamo_api
    session_id = _start(client)
    calls = {"stt": 0}

    async def transcribe(_audio, _filename):
        calls["stt"] += 1
        return LONG_SPEECH

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", transcribe)
    first = _speech(client, session_id)
    assert first.status_code == 200, first.text
    routes._active_engines.clear()
    replay = _speech(client, session_id)
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True
    assert calls["stt"] == 1
    assert _speech(client, session_id, body=b"different").status_code == 409

    state = repository.get_session_state(UserContext(user_id="alice"), session_id, consistent=True)
    assert "transcript" not in state["state"]
    sections = repository.list_session_sections(UserContext(user_id="alice"), session_id).items
    assert len(sections) == 1
    assert sections[0]["section"]["transcript"] == LONG_SPEECH
    recovered = client.get(f"/api/fundamentals/{session_id}/state").json()
    assert recovered["transcript"][0]["text"] == LONG_SPEECH


def test_sections_are_serialized_and_released_claim_is_retryable(monkeypatch):
    persistence = DynamoDBAadharPersistence(_repository(), UserContext(user_id="alice"))
    session_id = str(persistence.create(topic="A prompt"))
    first = persistence.claim_section(session_id, "one", "hash-one")
    monkeypatch.setattr("app.aadhar_persistence.CLAIM_WAIT_SECONDS", 0.0)
    with pytest.raises(AadharPersistenceError, match="processing"):
        persistence.claim_section(session_id, "two", "hash-two")
    persistence.release_section(session_id, first, "injected")
    retry = persistence.claim_section(session_id, "one", "hash-one")
    assert retry.claim_token and retry.claim_token != first.claim_token


def test_stt_and_each_secondary_provider_checkpoint_survive_retry(dynamo_api, monkeypatch):
    client, repository, _active_user = dynamo_api
    session_id = _start(client)
    calls = {"stt": 0, "local": 0, "azure": 0}

    async def transcribe(_audio, _filename):
        calls["stt"] += 1
        return LONG_SPEECH

    def local(*_args, **_kwargs):
        calls["local"] += 1
        return SpeechMetrics(duration_seconds=125, word_count=230)

    def azure(*_args, **_kwargs):
        calls["azure"] += 1
        if calls["azure"] == 1:
            raise RuntimeError("fail after local checkpoint")
        return unavailable_pronunciation("test")

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", transcribe)
    monkeypatch.setattr(routes, "analyze_audio", local)
    monkeypatch.setattr(routes, "assess_audio", azure)
    assert _speech(client, session_id).status_code == 500
    assert _speech(client, session_id).status_code == 200
    assert calls == {"stt": 1, "local": 1, "azure": 2}

    second_session = _start(client)
    calls.update({"stt": 0, "local": 0, "azure": 0})
    monkeypatch.setattr(routes, "assess_audio", lambda *_args, **_kwargs: (
        calls.__setitem__("azure", calls["azure"] + 1) or unavailable_pronunciation("test")
    ))
    original_complete = repository.complete_session_section
    failure = {"remaining": 1}

    def fail_once(*args, **kwargs):
        if failure["remaining"]:
            failure["remaining"] -= 1
            raise RuntimeError("after provider checkpoints")
        return original_complete(*args, **kwargs)

    monkeypatch.setattr(repository, "complete_session_section", fail_once)
    assert _speech(client, second_session).status_code == 500
    assert _speech(client, second_session).status_code == 200
    assert calls == {"stt": 1, "local": 1, "azure": 1}


def test_provider_evidence_and_long_transcript_fit_section_and_replay(dynamo_api, monkeypatch):
    client, repository, _active_user = dynamo_api
    session_id = _start(client)
    long_transcript = "word " * 5_000
    calls = {"stt": 0}

    async def transcribe(_audio, _filename):
        calls["stt"] += 1
        return long_transcript

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", transcribe)
    monkeypatch.setattr(routes, "assess_audio", lambda *_args, **_kwargs: {
        "status": "available", "PronScore": 80,
        "azure_recognition_text": "x" * 100_000,
        "difficult_words": [{"word": "w" * 500, "suggestion": "s" * 500} for _ in range(1000)],
    })
    response = _speech(client, session_id)
    assert response.status_code == 200, response.text
    assert len(response.json()["user_text"]) == 3_000
    assert len(response.json()["pronunciation"]["azure_recognition_text"]) == 512
    replay = _speech(client, session_id)
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert calls["stt"] == 1
    section = repository.list_session_sections(UserContext(user_id="alice"), session_id).items[0]
    assert len(section["section"]["transcript"]) == 24_000
    assert len(section["section"]["pronunciation"]["azure_recognition_text"]) == 4_000
    assert len(section["section"]["pronunciation"]["difficult_words"]) == 40


def test_vocabulary_is_normalized_owner_scoped_and_fills_learning_pages(dynamo_api):
    client, repository, active_user = dynamo_api
    card = {
        "source_type": "topic_term", "original_phrase": "",
        "suggested_term": "  Measurable   Outcome ",
        "simple_meaning": "a quantified result", "relevance": "project evidence",
        "topic_example": "The change produced a measurable outcome.", "usage_warning": "",
    }
    first = client.post("/api/fundamentals/vocabulary", json=card)
    second = client.post("/api/fundamentals/vocabulary", json={**card, "suggested_term": "measurable outcome"})
    assert first.status_code == second.status_code == 200
    assert first.json()["saved"] is True
    assert second.json()["already_saved"] is True
    owner = UserContext(user_id="alice")
    extra = client.post("/api/fundamentals/vocabulary", json={**card, "suggested_term": "articulate"})
    assert extra.status_code == 200
    raw_items = repository.list_vocabulary(owner, limit=100).items
    first_physical_id = str(raw_items[0]["normalized_word"])
    assert client.patch(f"/api/fundamentals/vocabulary/{first_physical_id}/mastery", json={"mastery_level": 4}).status_code == 200
    learning_page = client.get("/api/fundamentals/vocabulary?limit=1").json()
    assert len(learning_page["items"]) == 1
    assert learning_page["items"][0]["id"] != first_physical_id

    vocabulary_id = first.json()["id"]
    active_user["value"] = UserContext(user_id="bob")
    assert client.get("/api/fundamentals/vocabulary").json()["items"] == []
    assert client.patch(f"/api/fundamentals/vocabulary/{vocabulary_id}/mastery", json={"mastery_level": 2}).status_code == 404


def test_checkpointed_finalization_is_atomic_exactly_once(dynamo_api, monkeypatch):
    client, repository, _active_user = dynamo_api
    session_id = _start(client)
    assert _speech(client, session_id).status_code == 200
    llm = FundamentalsDynamoLLM()
    routes._active_engines[("alice", session_id)].llm = llm
    original_finalize = repository.finalize_claimed_session
    failure = {"remaining": 1}

    def fail_once(*args, **kwargs):
        if failure["remaining"]:
            failure["remaining"] -= 1
            raise RuntimeError("injected final transaction failure")
        return original_finalize(*args, **kwargs)

    monkeypatch.setattr(repository, "finalize_claimed_session", fail_once)
    with pytest.raises(RuntimeError, match="injected"):
        client.post(f"/api/fundamentals/{session_id}/finish")
    assert repository.get_report(UserContext(user_id="alice"), session_id, consistent=True) is None
    report = client.post(f"/api/fundamentals/{session_id}/finish")
    replay = client.post(f"/api/fundamentals/{session_id}/finish")
    assert report.status_code == replay.status_code == 200
    assert report.json() == replay.json()
    assert llm.calls == 1
    assert repository.get_progress(UserContext(user_id="alice"), scope="mode", mode="fundamentals", consistent=True)["completed_sessions"] == 1
    assert repository.get_progress(UserContext(user_id="alice"), scope="overall", consistent=True)["completed_sessions"] == 1
    assert repository.get_profile(UserContext(user_id="alice"), consistent=True)["weaknesses"] == ["[fundamentals] Use more precise transitions"]


def test_abandon_is_owner_scoped_and_idempotent(dynamo_api):
    client, _repository, active_user = dynamo_api
    session_id = _start(client)
    first = client.post(f"/api/fundamentals/{session_id}/abandon")
    second = client.post(f"/api/fundamentals/{session_id}/abandon")
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json() == {"session_id": session_id, "status": "abandoned", "report": None}
    active_user["value"] = UserContext(user_id="bob")
    assert client.post(f"/api/fundamentals/{session_id}/abandon").status_code == 404


def test_dynamodb_resolver_never_opens_sqlite(monkeypatch):
    repository = _repository()
    app = FastAPI()
    app.state.dynamodb_repository = repository
    request = Request({
        "type": "http", "method": "GET", "path": "/", "headers": [],
        "query_string": b"", "server": ("test", 80), "client": ("test", 1),
        "scheme": "http", "app": app,
        "state": {"current_user": UserContext(user_id="alice")},
    })
    monkeypatch.setattr("app.config.settings.persistence_backend", "dynamodb")
    monkeypatch.setattr("app.database.SessionLocal", lambda: (_ for _ in ()).throw(AssertionError("SQLite opened")))
    resolver = get_aadhar_persistence(request)
    assert isinstance(next(resolver), DynamoDBAadharPersistence)
    with pytest.raises(StopIteration):
        next(resolver)
