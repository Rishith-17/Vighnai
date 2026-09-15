"""Owner-scoped contracts for the conversation, confidence, and social dialogue modes.

These routes previously kept live engines in module-level dicts keyed by an
unowned integer session ID. Each test proves the replacement is owner-scoped,
restart-safe, replay-safe, and serialized per session.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.auth import UserContext
from app.dialogue_persistence import (
    DialoguePersistenceError,
    DynamoDBDialoguePersistence,
    dialogue_persistence_factory,
)
from app.dynamodb_client import DynamoDBClientAdapter
from app.dynamodb_repository import DynamoDBRepository
from app.engines.conversation import ConversationEngine
from app.engines.social import SocialEngine
from app.routes import conversation as conversation_routes
from app.routes import social as social_routes
from tests._evidence import LONG_SPEECH
from tests.test_dynamodb_repository import RecordingDynamoClient


class DialogueLLM:
    """Deterministic model double that also records how often scoring ran."""

    def __init__(self) -> None:
        self.score_calls = 0
        self.chat_calls = 0

    def chat(self, context, user_message, max_tokens=None, temperature=None):
        self.chat_calls += 1
        context.add_user_message(user_message)
        reply = f"Reply {self.chat_calls}"
        context.add_assistant_message(reply)
        return reply

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        self.score_calls += 1
        return json.dumps({
            "category_scores": {
                "confidence": 60, "warmth": 65, "humor": 55,
                "conversation_flow": 58, "active_listening": 62, "delivery": 60,
            },
            "overall_score": 60,
            "green_flags": ["Warm"], "red_flags": ["Too many questions"],
            "top_actions": ["Share more", "Add humor", "Slow down"],
            "strengths": ["Friendly"], "confidence_note": "Relax.", "summary": "Likable.",
        })


def _repository() -> DynamoDBRepository:
    identifiers = iter(f"opaque-dialogue-{index}" for index in range(1000))
    return DynamoDBRepository(
        DynamoDBClientAdapter(RecordingDynamoClient(), "test-table"),
        id_factory=lambda: next(identifiers),
        clock=lambda: datetime(2026, 9, 15, 10, 0, tzinfo=UTC),
    )


@pytest.fixture()
def dialogue_api(monkeypatch):
    repository = _repository()
    active_user = {"value": UserContext(user_id="alice")}
    llm = DialogueLLM()
    app = FastAPI()
    app.include_router(conversation_routes.router)
    app.include_router(social_routes.router)

    def override():
        yield lambda mode: DynamoDBDialoguePersistence(repository, active_user["value"], mode)

    app.dependency_overrides[dialogue_persistence_factory] = override
    for module, engine_class in (
        (conversation_routes, ConversationEngine),
        (social_routes, SocialEngine),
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


def _start_conversation(client: TestClient, mode: str = "conversation") -> str:
    response = client.post("/api/conversation/start", json={"mode": mode, "topic": "work"})
    assert response.status_code == 200, response.text
    return str(response.json()["session_id"])


def _say(client: TestClient, session_id: str, turn_id: str, body: bytes = b"voice", mode: str = "conversation"):
    return client.post(
        "/api/conversation/message",
        data={"session_id": session_id, "client_turn_id": turn_id, "mode": mode},
        files={"audio": ("clip.webm", body, "audio/webm")},
    )


def test_conversation_ids_are_opaque_and_cross_owner_access_is_invisible(dialogue_api):
    client, _repository, active_user, _llm = dialogue_api
    session_id = _start_conversation(client)
    assert session_id.startswith("opaque-dialogue-")
    assert _say(client, session_id, "turn-1").status_code == 200

    active_user["value"] = UserContext(user_id="bob")
    assert _say(client, session_id, "turn-2").status_code == 404
    assert client.post(f"/api/conversation/{session_id}/end").status_code == 404
    assert client.post(f"/api/conversation/{session_id}/abandon").status_code == 404

    active_user["value"] = UserContext(user_id="alice")
    assert client.post(f"/api/conversation/{session_id}/abandon").json()["status"] == "abandoned"


def test_conversation_survives_restart_and_replays_each_turn_once(dialogue_api):
    client, repository, _active_user, llm = dialogue_api
    session_id = _start_conversation(client)

    first = _say(client, session_id, "stable-turn", b"same-audio")
    assert first.status_code == 200
    assert first.json()["recorded"] is True
    calls_after_first = llm.chat_calls

    # No process-local cache exists, so this request rebuilds from DynamoDB.
    replay = _say(client, session_id, "stable-turn", b"same-audio")
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True
    assert llm.chat_calls == calls_after_first

    conflict = _say(client, session_id, "stable-turn", b"different-audio")
    assert conflict.status_code == 409

    owner = UserContext(user_id="alice")
    turns = repository.list_session_turns(owner, session_id).items
    assert len(turns) == 1
    assert [entry["role"] for entry in turns[0]["entries"]] == ["user", "assistant"]
    state = repository.get_session_state(owner, session_id, consistent=True)["state"]
    # The growing transcript is never copied back into bounded session state.
    assert "transcript" not in state
    assert state["context_messages"]


def test_conversation_requires_evidence_and_closes_empty_attempts(dialogue_api):
    client, repository, _active_user, _llm = dialogue_api
    session_id = _start_conversation(client)

    ended = client.post(f"/api/conversation/{session_id}/end")
    assert ended.status_code == 422
    owner = UserContext(user_id="alice")
    # An attempt with no participant speech is closed out, never left active.
    assert repository.get_session_state(owner, session_id, consistent=True)["status"] == "abandoned"
    assert repository.get_report(owner, session_id, consistent=True) is None


def test_conversation_completes_after_enough_turns(dialogue_api):
    client, repository, _active_user, _llm = dialogue_api
    session_id = _start_conversation(client)
    for index in range(ConversationEngine.MINIMUM_TURNS):
        assert _say(client, session_id, f"turn-{index}", f"audio-{index}".encode()).status_code == 200

    ended = client.post(f"/api/conversation/{session_id}/end")
    assert ended.status_code == 200
    assert ended.json()["turn_count"] == ConversationEngine.MINIMUM_TURNS
    owner = UserContext(user_id="alice")
    assert repository.get_session_state(owner, session_id, consistent=True)["status"] == "completed"
    # Conversation has no score of its own, so it must not fabricate progress.
    assert repository.get_progress(owner, scope="mode", mode="conversation") is None


def test_confidence_and_conversation_sessions_cannot_cross_modes(dialogue_api):
    client, _repository, _active_user, _llm = dialogue_api
    confidence_id = _start_conversation(client, mode="confidence")
    # A confidence session is reachable through the shared dialogue routes...
    assert client.post(f"/api/conversation/{confidence_id}/abandon").json()["status"] == "abandoned"

    conversation_id = _start_conversation(client, mode="conversation")
    # ...but a turn declared for the wrong mode cannot reach it.
    assert _say(client, conversation_id, "turn-1", mode="confidence").status_code == 404


def test_turns_are_serialized_per_session(dialogue_api, monkeypatch):
    _client, repository, _active_user, _llm = dialogue_api
    persistence = DynamoDBDialoguePersistence(repository, UserContext(user_id="alice"), "conversation")
    engine = ConversationEngine(persistence, llm=DialogueLLM())
    session_id = str(engine.start_session(topic="work")["session_id"])

    first = persistence.claim_turn(session_id, "one", "hash-one")
    monkeypatch.setattr("app.dialogue_persistence.CLAIM_WAIT_SECONDS", 0.0)
    with pytest.raises(DialoguePersistenceError, match="still processing"):
        persistence.claim_turn(session_id, "two", "hash-two")

    persistence.release_turn(session_id, first)
    retry = persistence.claim_turn(session_id, "one", "hash-one")
    assert retry.claim_token and retry.claim_token != first.claim_token


def test_social_roleplay_is_owner_scoped_restart_safe_and_scored_once(dialogue_api):
    client, repository, active_user, llm = dialogue_api
    started = client.post("/api/social/roleplay/start", json={"scenario": "date", "difficulty": 3})
    assert started.status_code == 200, started.text
    session_id = str(started.json()["session_id"])
    assert started.json()["persona_mood"]

    for index in range(SocialEngine.MINIMUM_TURNS):
        response = client.post(
            "/api/social/roleplay/message",
            data={"session_id": session_id, "client_turn_id": f"turn-{index}"},
            files={"audio": ("r.webm", f"audio-{index}".encode(), "audio/webm")},
        )
        assert response.status_code == 200, response.text
        assert response.json()["response_text"]
        assert response.json()["persona_mood"]

    owner = UserContext(user_id="alice")
    # Persona drift is durable, not held in process memory.
    persona = repository.get_session_state(owner, session_id, consistent=True)["state"]["persona"]
    assert persona["name"]
    assert 0 <= persona["warmth"] <= 100

    report = client.post(f"/api/social/roleplay/{session_id}/end")
    replay = client.post(f"/api/social/roleplay/{session_id}/end")
    assert report.status_code == replay.status_code == 200
    assert report.json()["overall_score"] == 60
    assert replay.json()["overall_score"] == 60
    assert llm.score_calls == 1
    assert repository.get_report(owner, session_id, consistent=True)["report"]["overall_score"] == 60
    assert repository.get_progress(owner, scope="mode", mode="social", consistent=True)["completed_sessions"] == 1
    assert "[social]" in " ".join(repository.get_profile(owner, consistent=True)["weaknesses"])

    active_user["value"] = UserContext(user_id="bob")
    assert client.post(f"/api/social/roleplay/{session_id}/end").status_code == 404
    assert client.get("/api/social/progress").json()["history"] == {}


def test_social_progress_reports_only_this_owner(dialogue_api):
    client, repository, active_user, _llm = dialogue_api
    session = repository.create_session(
        UserContext(user_id="alice"), mode="social", initial_state={}, title="Cafe",
    )
    repository.finalize_session(
        UserContext(user_id="alice"), session.session_id,
        expected_state_version=1,
        report={"overall_score": 70, "category_scores": {"warmth": 80, "humor": None}},
    )
    history = client.get("/api/social/progress").json()["history"]
    assert history["warmth"] == [{"score": 8.0, "at": "2026-09-15T10:00:00Z"}]
    assert "humor" not in history

    active_user["value"] = UserContext(user_id="bob")
    assert client.get("/api/social/progress").json()["history"] == {}


def test_dialogue_resolver_requires_identity_and_never_opens_sqlite(monkeypatch):
    repository = _repository()
    app = FastAPI()
    app.state.dynamodb_repository = repository
    monkeypatch.setattr("app.config.settings.persistence_backend", "dynamodb")
    monkeypatch.setattr(
        "app.database.SessionLocal",
        lambda: (_ for _ in ()).throw(AssertionError("SQLite opened in DynamoDB mode")),
    )

    def build(state: dict) -> Request:
        return Request({
            "type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b"",
            "server": ("test", 80), "client": ("test", 1), "scheme": "http", "app": app,
            "state": state,
        })

    with pytest.raises(Exception) as unauthenticated:
        next(dialogue_persistence_factory(build({})))
    assert unauthenticated.value.status_code == 401

    resolver = dialogue_persistence_factory(build({"current_user": UserContext(user_id="alice")}))
    factory = next(resolver)
    assert isinstance(factory("social"), DynamoDBDialoguePersistence)
    with pytest.raises(ValueError, match="Unsupported dialogue mode"):
        factory("interview")
    with pytest.raises(StopIteration):
        next(resolver)
