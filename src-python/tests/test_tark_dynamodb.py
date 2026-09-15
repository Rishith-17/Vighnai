"""Focused owner-scoped DynamoDB persistence coverage for Tark."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.auth import UserContext
from app.dynamodb_client import DynamoDBClientAdapter
from app.dynamodb_repository import DynamoDBRepository
from app.engines.project_defense import ProjectDefenseEngine
from app.routes import project_defense as routes
from app.tark_persistence import (
    GRILL_OPERATION_KIND,
    GRILL_START_OPERATION_ID,
    GRILL_START_OPERATION_KIND,
    PRESENTATION_OPERATION_KIND,
    DynamoDBTarkPersistence,
    TarkPersistenceError,
    bound_request_hash,
    get_tark_persistence,
    turn_operation_id,
)
from tests._evidence import LONG_SPEECH
from tests.test_dynamodb_repository import RecordingDynamoClient


PROJECT = {
    "title": "Opaque PayFlow",
    "problem": "Slow settlement for small businesses",
    "solution": "An event-driven settlement API",
    "tech": "Python and a queue",
    "role": "I owned the API and data model",
    "results": "Latency improved by forty percent",
    "notes": "Load testing is incomplete",
}


class TarkDynamoLLM:
    def __init__(self) -> None:
        self.score_calls = 0

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        self.score_calls += 1
        return json.dumps({
            "category_scores": {
                "understanding_depth": 70,
                "defense_of_decisions": 68,
                "technical_credibility": 66,
                "clarity": 72,
                "handling_pressure": 65,
            },
            "overall_score": 68,
            "poke_holes": ["Broaden load-test evidence"],
            "top_actions": ["Quantify limits", "State trade-offs", "Prepare failure cases"],
            "strengths": ["Grounded decision-making"],
            "confidence_note": "Continue naming uncertainty directly.",
            "summary": "A credible chain of reasoning.",
        })


def _repository() -> DynamoDBRepository:
    identifiers = iter([f"opaque-tark-{index}" for index in range(500)])
    return DynamoDBRepository(
        DynamoDBClientAdapter(RecordingDynamoClient(), "test-table"),
        id_factory=lambda: next(identifiers),
        clock=lambda: datetime(2026, 9, 14, 10, 0, tzinfo=UTC),
    )


@pytest.fixture()
def dynamo_api(monkeypatch):
    repository = _repository()
    active_user = {"value": UserContext(user_id="alice")}
    llm = TarkDynamoLLM()
    app = FastAPI()
    app.include_router(routes.router)

    def persistence_override():
        yield DynamoDBTarkPersistence(repository, active_user["value"])

    app.dependency_overrides[get_tark_persistence] = persistence_override
    original_init = routes.ProjectDefenseEngine.__init__
    monkeypatch.setattr(
        routes.ProjectDefenseEngine,
        "__init__",
        lambda self, persistence, llm=None: original_init(self, persistence, llm=llm or globals_llm),
    )
    globals_llm = llm
    routes._active_engines.clear()
    try:
        with TestClient(app) as client:
            yield client, repository, active_user, llm
    finally:
        routes._active_engines.clear()


def _start(client: TestClient) -> tuple[dict, dict[str, str]]:
    response = client.post("/api/project-defense/start", json={
        "project": PROJECT,
        "panel_type": "technical",
        "intensity": 4,
    })
    assert response.status_code == 200, response.text
    payload = response.json()
    return payload, {"X-Session-Capability": payload["access_token"]}


def _speech(session_id: str, turn_id: str, token: str, body: bytes = b"voice") -> dict:
    return {
        "data": {"session_id": session_id, "client_turn_id": turn_id, "access_token": token},
        "files": {"audio": ("clip.webm", body, "audio/webm")},
    }


def test_owner_lookup_precedes_capability_and_ids_are_opaque(dynamo_api):
    client, _repository, active_user, _llm = dynamo_api
    started, headers = _start(client)
    session_id = started["session_id"]
    assert session_id.startswith("opaque-tark-")
    assert client.get(f"/api/project-defense/{session_id}/state", headers=headers).status_code == 200

    active_user["value"] = UserContext(user_id="bob")
    copied = client.get(f"/api/project-defense/{session_id}/state", headers=headers)
    assert copied.status_code == 404

    active_user["value"] = UserContext(user_id="alice")
    wrong = client.get(
        f"/api/project-defense/{session_id}/state",
        headers={"X-Session-Capability": "wrong-capability"},
    )
    assert wrong.status_code == 403


def test_restart_rehydrates_immutable_turn_and_hash_replay(dynamo_api, monkeypatch):
    client, _repository, _active_user, _llm = dynamo_api
    started, headers = _start(client)
    session_id, token = started["session_id"], started["access_token"]
    calls = {"count": 0}

    async def transcribe(_audio, _filename):
        calls["count"] += 1
        return LONG_SPEECH

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", transcribe)
    request = _speech(session_id, "stable-turn", token, b"same-audio")
    first = client.post("/api/project-defense/message", **request)
    assert first.status_code == 200, first.text
    routes._active_engines.clear()
    recovered = client.get(f"/api/project-defense/{session_id}/state", headers=headers)
    assert recovered.status_code == 200
    assert recovered.json()["turn_count"] == 1
    assert recovered.json()["transcript"][0]["text"] == started["opening_message"]
    assert recovered.json()["transcript"][-1]["text"] == LONG_SPEECH

    replay = client.post("/api/project-defense/message", **request)
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True
    assert calls["count"] == 1
    conflict = client.post(
        "/api/project-defense/message",
        **_speech(session_id, "stable-turn", token, b"different-audio"),
    )
    assert conflict.status_code == 409


def test_different_turns_are_serialized_and_release_is_retryable(monkeypatch):
    repository = _repository()
    persistence = DynamoDBTarkPersistence(repository, UserContext(user_id="alice"))
    engine = ProjectDefenseEngine(persistence, llm=TarkDynamoLLM())
    started = engine.start(PROJECT, "technical", 4)
    session_id = started["session_id"]
    first = persistence.claim_operation(
        session_id,
        turn_operation_id(PRESENTATION_OPERATION_KIND, "one"),
        PRESENTATION_OPERATION_KIND,
        bound_request_hash(PRESENTATION_OPERATION_KIND, "hash-one"),
    )
    monkeypatch.setattr("app.tark_persistence.CLAIM_WAIT_SECONDS", 0.0)
    with pytest.raises(TarkPersistenceError, match="still processing"):
        persistence.claim_operation(
            session_id,
            turn_operation_id(PRESENTATION_OPERATION_KIND, "two"),
            PRESENTATION_OPERATION_KIND,
            bound_request_hash(PRESENTATION_OPERATION_KIND, "hash-two"),
        )
    persistence.release_operation(session_id, first)
    retry = persistence.claim_operation(
        session_id,
        turn_operation_id(PRESENTATION_OPERATION_KIND, "one"),
        PRESENTATION_OPERATION_KIND,
        bound_request_hash(PRESENTATION_OPERATION_KIND, "hash-one"),
    )
    assert retry.claim_token and retry.claim_token != first.claim_token
    persistence.release_operation(session_id, retry)
    grill_claim = persistence.claim_operation(
        session_id,
        turn_operation_id(GRILL_OPERATION_KIND, "one"),
        GRILL_OPERATION_KIND,
        bound_request_hash(GRILL_OPERATION_KIND, "hash-one"),
    )
    assert grill_claim.operation_id != first.operation_id
    persistence.release_operation(session_id, grill_claim)


def _complete_mutation(
    persistence: DynamoDBTarkPersistence,
    session_id: str,
    operation_id: str,
    operation_kind: str,
    mutate,
):
    request_hash = bound_request_hash(operation_kind, operation_id)
    claim = persistence.claim_operation(
        session_id, operation_id, operation_kind, request_hash
    )
    engine = ProjectDefenseEngine.rehydrate_with_persistence(persistence, session_id)
    start = len(engine.snapshot()["transcript"])
    response = mutate(engine)
    snapshot = engine.snapshot()
    persistence.complete_operation(
        session_id,
        claim,
        snapshot,
        snapshot["transcript"][start:],
        response,
    )


def test_checkpointed_scoring_and_atomic_finalization_are_exactly_once(monkeypatch):
    repository = _repository()
    persistence = DynamoDBTarkPersistence(repository, UserContext(user_id="alice"))
    llm = TarkDynamoLLM()
    engine = ProjectDefenseEngine(persistence, llm=llm)
    session_id = str(engine.start(PROJECT, "technical", 4)["session_id"])

    _complete_mutation(
        persistence, session_id,
        turn_operation_id(PRESENTATION_OPERATION_KIND, "presentation"),
        PRESENTATION_OPERATION_KIND,
        lambda current: current.add_presentation(LONG_SPEECH, persist=False),
    )
    _complete_mutation(
        persistence, session_id, GRILL_START_OPERATION_ID, GRILL_START_OPERATION_KIND,
        lambda current: current.begin_grill(persist=False),
    )
    for index in range(8):
        _complete_mutation(
            persistence, session_id,
            turn_operation_id(GRILL_OPERATION_KIND, f"answer-{index}"),
            GRILL_OPERATION_KIND,
            lambda current: current.answer(
                "I built the API, compared the trade-off, measured latency, and would revise the limitation after load-test evidence.",
                persist=False,
            ),
        )
        current = ProjectDefenseEngine.rehydrate_with_persistence(persistence, session_id)
        if current.current_grill_response()["grill_complete"]:
            break
    assert current.current_grill_response()["grill_complete"] is True

    original_finalize = repository.finalize_claimed_session
    failures = {"remaining": 1}

    def fail_after_checkpoint(*args, **kwargs):
        if failures["remaining"]:
            failures["remaining"] -= 1
            raise RuntimeError("injected final transaction failure")
        return original_finalize(*args, **kwargs)

    monkeypatch.setattr(repository, "finalize_claimed_session", fail_after_checkpoint)
    with pytest.raises(RuntimeError, match="injected"):
        ProjectDefenseEngine.rehydrate_with_persistence(
            persistence, session_id, llm=llm
        ).finish()
    assert llm.score_calls == 1

    report = ProjectDefenseEngine.rehydrate_with_persistence(
        persistence, session_id, llm=llm
    ).finish()
    replay = ProjectDefenseEngine.rehydrate_with_persistence(
        persistence, session_id, llm=llm
    ).finish()
    assert report == replay
    assert llm.score_calls == 1
    assert repository.get_report(persistence.user, session_id, consistent=True)["report"] == report
    assert repository.get_progress(
        persistence.user, scope="mode", mode="project_defense", consistent=True
    )["completed_sessions"] == 1
    assert repository.get_progress(
        persistence.user, scope="overall", consistent=True
    )["completed_sessions"] == 1


def test_dynamodb_resolver_never_opens_sqlite(monkeypatch):
    repository = _repository()
    app = FastAPI()
    app.state.dynamodb_repository = repository
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [],
        "query_string": b"",
        "server": ("test", 80),
        "client": ("test", 1),
        "scheme": "http",
        "app": app,
        "state": {"current_user": UserContext(user_id="alice")},
    }
    request = Request(scope)
    monkeypatch.setattr("app.config.settings.persistence_backend", "dynamodb")
    monkeypatch.setattr(
        "app.database.SessionLocal",
        lambda: (_ for _ in ()).throw(AssertionError("SQLite opened in DynamoDB mode")),
    )
    resolver = get_tark_persistence(request)
    persistence = next(resolver)
    assert isinstance(persistence, DynamoDBTarkPersistence)
    with pytest.raises(StopIteration):
        next(resolver)


def test_dynamodb_abandon_is_owner_scoped_and_idempotent():
    repository = _repository()
    alice = DynamoDBTarkPersistence(repository, UserContext(user_id="alice"))
    engine = ProjectDefenseEngine(alice, llm=TarkDynamoLLM())
    session_id = str(engine.start(PROJECT, "technical", 4)["session_id"])
    first = engine.abandon()
    second = ProjectDefenseEngine.rehydrate_with_persistence(
        alice, session_id, llm=TarkDynamoLLM()
    ).abandon()
    assert first == second == {
        "session_id": session_id,
        "status": "abandoned",
        "report": None,
    }
    bob = DynamoDBTarkPersistence(repository, UserContext(user_id="bob"))
    with pytest.raises(TarkPersistenceError, match="not found"):
        bob.load(session_id)
