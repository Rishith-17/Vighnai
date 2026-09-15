"""Owner-isolation contracts for the shared profile/home/progress/telemetry surfaces.

These routes previously shared one global SQLite profile row and global
aggregate tables. Each test here asserts that one authenticated owner can no
longer observe or overwrite another owner's data.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.auth import UserContext
from app.dynamodb_client import DynamoDBClientAdapter
from app.dynamodb_repository import DynamoDBRepository
from app.owner_persistence import (
    DynamoDBOwnerPersistence,
    get_owner_persistence,
    sanitize_profile_patch,
)
from app.routes import home as home_routes
from app.routes import profile as profile_routes
from app.routes import progress as progress_routes
from app.routes import telemetry as telemetry_routes
from tests.test_dynamodb_repository import RecordingDynamoClient


def _repository() -> DynamoDBRepository:
    identifiers = iter(f"opaque-owner-{index}" for index in range(1000))
    return DynamoDBRepository(
        DynamoDBClientAdapter(RecordingDynamoClient(), "test-table"),
        id_factory=lambda: next(identifiers),
        clock=lambda: datetime(2026, 9, 15, 10, 0, tzinfo=UTC),
    )


@pytest.fixture()
def owner_api():
    repository = _repository()
    active_user = {"value": UserContext(user_id="alice")}
    app = FastAPI()
    for module in (profile_routes, home_routes, progress_routes, telemetry_routes):
        app.include_router(module.router)

    def override():
        yield DynamoDBOwnerPersistence(repository, active_user["value"])

    app.dependency_overrides[get_owner_persistence] = override
    with TestClient(app) as client:
        yield client, repository, active_user


def test_profile_is_per_owner_and_never_shared(owner_api):
    client, _repository, active_user = owner_api
    onboarding = client.post("/api/profile/onboarding", json={
        "name": "Alice",
        "career_goal": "Backend engineering",
        "target_role": "Backend Engineer",
        "current_english_level": "advanced",
        "main_goals": ["Interviews"],
        "preferred_practice_duration": 20,
    })
    assert onboarding.status_code == 200

    alice = client.get("/api/profile").json()
    assert alice["name"] == "Alice"
    assert alice["target_role"] == "Backend Engineer"
    assert alice["onboarding_completed"] is True

    active_user["value"] = UserContext(user_id="bob")
    bob = client.get("/api/profile").json()
    assert bob["name"] == ""
    assert bob["target_role"] == ""
    assert bob["onboarding_completed"] is False

    # Bob writing his own profile must not touch Alice's.
    assert client.patch("/api/profile", json={"name": "Bob"}).status_code == 200
    assert client.get("/api/profile").json()["name"] == "Bob"
    active_user["value"] = UserContext(user_id="alice")
    assert client.get("/api/profile").json()["name"] == "Alice"


def test_profile_patch_rejects_unknown_and_oversized_input(owner_api):
    client, _repository, _active_user = owner_api
    # Unknown fields cannot reach storage even if a client sends them.
    response = client.patch("/api/profile", json={"name": "Alice", "weaknesses": ["forged"]})
    assert response.status_code == 200
    assert response.json()["updated_fields"] == ["name"]
    assert client.get("/api/profile").json()["weaknesses"] == []

    assert client.patch("/api/profile", json={"name": "x" * 200}).status_code == 422
    assert client.patch("/api/profile", json={"preferred_practice_duration": 0}).status_code == 422
    assert client.patch("/api/profile", json={}).json()["status"] == "no_changes"


def test_sanitize_profile_patch_bounds_text_and_lists():
    clean = sanitize_profile_patch({
        "name": "  Alice  ",
        "interests": ["a" * 200, "", "reading", "reading"],
        "preferred_practice_duration": 10_000,
        "unknown_field": "ignored",
    })
    assert clean["name"] == "Alice"
    assert clean["interests"] == ["a" * 120, "reading"]
    assert clean["preferred_practice_duration"] == 240
    assert "unknown_field" not in clean


def test_home_progress_and_learning_show_only_the_calling_owner(owner_api):
    client, repository, active_user = owner_api
    alice, bob = UserContext(user_id="alice"), UserContext(user_id="bob")
    session = repository.create_session(alice, mode="social", initial_state={}, title="Cafe chat")
    repository.finalize_session(
        alice,
        session.session_id,
        expected_state_version=1,
        report={"overall_score": 78, "category_scores": {"warmth": 80}, "top_actions": ["Ask more"]},
        progress=[
            __import__("app.dynamodb_repository", fromlist=["ProgressProjection"]).ProgressProjection(
                scope="mode", mode="social", values={"completed_sessions": 1, "latest_score": 78},
            ),
        ],
    )
    repository.record_mistake(
        alice, signature="i has gone",
        values={"original_text": "I has gone", "correction": "I have gone", "category": "grammar"},
    )
    repository.record_mistake(
        alice, signature="i has gone",
        values={"original_text": "I has gone", "correction": "I have gone", "category": "grammar"},
    )
    repository.put_memory(alice, "confidence", {"value": "Opens strongly"})

    home = client.get("/api/home").json()
    assert [item["topic"] for item in home["recent_sessions"]] == ["Cafe chat"]
    assert home["scores"] == {"social_overall": 7.8}
    assert home["recurring_weaknesses"][0]["frequency"] == 2
    assert home["daily_plan"]

    progress = client.get("/api/progress").json()
    assert progress["session_counts"]["social"] == 1
    assert progress["session_counts"]["total"] == 1
    assert progress["mode_progress"]["social"]["latest_score"] == 78
    assert progress["strict_reports"][0]["overall_score"] == 78
    assert progress["strict_reports"][0]["category_scores"] == {"warmth": 80}
    assert progress["recurring_weaknesses"][0]["text"] == "I has gone"

    detail = client.get("/api/progress/modes/social").json()
    assert [report["overall_score"] for report in detail["reports"]] == [78]
    assert client.get("/api/progress/modes/not-a-mode").status_code == 404

    learning = client.get("/api/profile/learning").json()
    assert learning["observations"] == [{"key": "confidence", "value": "Opens strongly"}]
    assert learning["recurring_mistakes"][0]["frequency"] == 2

    active_user["value"] = bob
    assert client.get("/api/home").json()["recent_sessions"] == []
    assert client.get("/api/home").json()["recurring_weaknesses"] == []
    bob_progress = client.get("/api/progress").json()
    assert bob_progress["session_counts"]["total"] == 0
    assert bob_progress["mode_progress"] == {}
    assert bob_progress["strict_reports"] == []
    assert client.get("/api/progress/modes/social").json()["reports"] == []
    assert client.get("/api/profile/learning").json()["observations"] == []


def test_history_is_owner_scoped_and_bounded(owner_api):
    client, repository, active_user = owner_api
    session = repository.create_session(
        UserContext(user_id="alice"), mode="fundamentals", initial_state={}, title="Speaking",
    )
    repository.finalize_session(
        UserContext(user_id="alice"), session.session_id,
        expected_state_version=1, report={"overall_score": 64},
    )

    history = client.get("/api/progress/history").json()["sessions"]
    assert len(history) == 1
    assert history[0]["score"] == 64
    assert history[0]["score_scale"] == "0-100"
    assert history[0]["status"] == "completed"

    assert client.get("/api/progress/history?limit=0").status_code == 422
    assert client.get("/api/progress/history?limit=999").status_code == 422

    active_user["value"] = UserContext(user_id="bob")
    assert client.get("/api/progress/history").json()["sessions"] == []


def test_telemetry_events_are_written_into_the_caller_partition(owner_api):
    client, repository, active_user = owner_api
    accepted = client.post("/api/telemetry/events", json={
        "schema_version": 1, "event_name": "session_started", "mode": "social", "source": "direct",
    })
    assert accepted.status_code == 202

    def event_count(user: UserContext) -> int:
        return len([
            item for item in repository.export_owner_page(user).items
            if item["entity_type"] == "telemetry"
        ])

    assert event_count(UserContext(user_id="alice")) == 1
    assert event_count(UserContext(user_id="bob")) == 0

    active_user["value"] = UserContext(user_id="bob")
    assert client.post("/api/telemetry/events", json={
        "schema_version": 1, "event_name": "session_completed", "mode": "social",
    }).status_code == 202
    assert event_count(UserContext(user_id="alice")) == 1
    assert event_count(UserContext(user_id="bob")) == 1

    # The closed schema still rejects free-form content.
    assert client.post("/api/telemetry/events", json={
        "schema_version": 1, "event_name": "session_started", "mode": "social",
        "source": "direct", "note": "transcript text",
    }).status_code == 422


def test_owner_resolver_requires_identity_and_never_opens_sqlite(monkeypatch):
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
        next(get_owner_persistence(build({})))
    assert unauthenticated.value.status_code == 401

    resolver = get_owner_persistence(build({"current_user": UserContext(user_id="alice")}))
    assert isinstance(next(resolver), DynamoDBOwnerPersistence)
    with pytest.raises(StopIteration):
        next(resolver)
