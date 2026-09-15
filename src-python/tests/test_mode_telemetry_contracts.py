"""Contracts for canonical generic modes and privacy-safe product telemetry."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import ProductEvent
from app.dialogue_persistence import SQLDialoguePersistence, dialogue_persistence_factory
from app.engines.conversation import ConversationEngine
from app.owner_persistence import SQLOwnerPersistence, get_owner_persistence
from app.routes.conversation import router as conversation_router
from app.routes.telemetry import router as telemetry_router


class ContractLLM:
    """Offline model double: these contracts must never call a real provider."""

    def chat(self, context, user_message, max_tokens=None, temperature=None):
        context.add_user_message(user_message)
        context.add_assistant_message("Let's begin.")
        return "Let's begin."

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        return "{}"


@pytest.fixture()
def contract_app(monkeypatch):
    original_init = ConversationEngine.__init__
    monkeypatch.setattr(
        ConversationEngine,
        "__init__",
        lambda self, db, llm=None: original_init(self, db, llm=ContractLLM()),
    )
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    app = FastAPI()
    app.include_router(conversation_router)
    app.include_router(telemetry_router)

    def override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    def override_owner_persistence():
        db = TestingSession()
        try:
            yield SQLOwnerPersistence(db)
        finally:
            db.close()

    def override_dialogue_factory():
        db = TestingSession()
        try:
            yield lambda mode: SQLDialoguePersistence(db, mode)
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_owner_persistence] = override_owner_persistence
    app.dependency_overrides[dialogue_persistence_factory] = override_dialogue_factory
    yield app, TestingSession
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture()
def client(contract_app):
    app, _ = contract_app
    return TestClient(app)


def test_generic_session_start_accepts_only_implemented_modes(client):
    for mode in ("conversation", "confidence"):
        response = client.post("/api/conversation/start", json={"mode": mode, "topic": "Safe topic"})
        assert response.status_code == 200, response.text

    for invalid_mode in ("interview", "Warm-up", "Interview", "Review", "presentation", "social"):
        response = client.post("/api/conversation/start", json={"mode": invalid_mode})
        assert response.status_code == 422, (invalid_mode, response.text)


def test_telemetry_accepts_allowlisted_dimensions_and_persists_event(client, contract_app):
    response = client.post(
        "/api/telemetry/events",
        json={
            "schema_version": 1,
            "event_name": "recommendation_selected",
            "mode": "conversation",
            "source": "coach",
        },
    )
    assert response.status_code == 202, response.text

    _, TestingSession = contract_app
    with TestingSession() as db:
        event = db.scalar(select(ProductEvent))
        assert event is not None
        assert event.event_name == "recommendation_selected"
        assert event.mode == "conversation"
        assert event.source == "coach"
        assert event.outcome is None


def test_telemetry_rejects_personal_or_conversation_content(client):
    private_fields = {
        "transcript": "private conversation",
        "topic": "user-derived topic",
        "name": "Private Name",
        "session_id": 42,
        "filename": "resume.pdf",
        "project": "Secret project",
    }

    for field, value in private_fields.items():
        response = client.post(
            "/api/telemetry/events",
            json={"schema_version": 1, "event_name": "session_started", "mode": "conversation", field: value},
        )
        assert response.status_code == 422, (field, response.text)


def test_telemetry_rejects_unknown_events_modes_and_dimensions(client):
    invalid_payloads = [
        {"schema_version": 1, "event_name": "unknown_event"},
        {"schema_version": 1, "event_name": "session_started", "mode": "Warm-up"},
        {"schema_version": 2, "event_name": "session_started", "mode": "conversation"},
        {"schema_version": 1, "event_name": "session_started", "mode": "conversation", "source": "raw_upload"},
    ]

    for payload in invalid_payloads:
        response = client.post("/api/telemetry/events", json=payload)
        assert response.status_code == 422, (payload, response.text)


def test_telemetry_rejects_dimensions_from_another_event_contract(client):
    invalid_payloads = [
        {
            "schema_version": 1,
            "event_name": "retry_completed",
            "mode": "social",
            "source": "section",
        },
        {
            "schema_version": 1,
            "event_name": "session_completed",
            "mode": "conversation",
            "outcome": "offline",
        },
        {
            "schema_version": 1,
            "event_name": "onboarding_completed",
            "outcome": "persisted",
            "mode": "conversation",
        },
    ]

    for payload in invalid_payloads:
        response = client.post("/api/telemetry/events", json=payload)
        assert response.status_code == 422, (payload, response.text)


def test_session_start_accepts_each_controlled_launch_source(client):
    for source in ("section", "coach", "coach_fallback", "daily_plan", "direct"):
        response = client.post(
            "/api/telemetry/events",
            json={
                "schema_version": 1,
                "event_name": "session_started",
                "mode": "conversation",
                "source": source,
            },
        )
        assert response.status_code == 202, (source, response.text)
