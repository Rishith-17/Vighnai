"""Guards for the production persistence and startup posture.

Production must run entirely on owner-scoped DynamoDB. These tests pin that
contract so a future change cannot silently reintroduce shared local state.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI

from app.config import Settings, settings
from app.database import get_db, require_local_sqlite

ROUTES_DIR = Path(__file__).resolve().parents[1] / "app" / "routes"


def test_no_route_module_depends_on_local_sqlite():
    """Every request path resolves persistence through an owner-scoped boundary."""
    offenders = []
    for module in sorted(ROUTES_DIR.glob("*.py")):
        source = module.read_text(encoding="utf-8")
        if "get_db" in source or "SessionLocal" in source:
            offenders.append(module.name)
    assert offenders == [], (
        f"These route modules still reach for local SQLite directly: {offenders}"
    )


def test_local_sqlite_is_refused_outside_development(monkeypatch):
    monkeypatch.setattr(settings, "app_environment", "production")
    with pytest.raises(RuntimeError, match="production requires owner-scoped DynamoDB"):
        require_local_sqlite()
    with pytest.raises(RuntimeError, match="production requires owner-scoped DynamoDB"):
        next(get_db())

    monkeypatch.setattr(settings, "app_environment", "development")
    # Development keeps working so local contributors are unaffected.
    require_local_sqlite()
    session = next(get_db())
    session.close()


def test_production_configuration_requires_dynamodb_and_forbids_local_endpoint():
    production = Settings(app_environment="production", persistence_backend="sqlite")
    with pytest.raises(ValueError, match="PERSISTENCE_BACKEND=dynamodb"):
        production.validate_persistence_configuration()

    local_endpoint = Settings(
        app_environment="production",
        persistence_backend="dynamodb",
        dynamodb_table_name="table",
        dynamodb_region="ap-south-1",
        dynamodb_endpoint_url="http://127.0.0.1:8000",
    )
    with pytest.raises(ValueError, match="custom DynamoDB endpoint is forbidden"):
        local_endpoint.validate_persistence_configuration()

    unknown = Settings(app_environment="development", persistence_backend="postgres")
    with pytest.raises(ValueError, match="sqlite or dynamodb"):
        unknown.validate_persistence_configuration()


@pytest.mark.asyncio
async def test_startup_does_not_initialize_sqlite_in_dynamodb_mode(monkeypatch):
    """Selecting DynamoDB must never create or migrate a local database."""
    import main

    monkeypatch.setattr(settings, "persistence_backend", "dynamodb")
    monkeypatch.setattr(settings, "app_environment", "development")
    monkeypatch.setattr(settings, "dynamodb_table_name", "table")
    monkeypatch.setattr(settings, "dynamodb_region", "ap-south-1")
    monkeypatch.setattr(main, "create_dynamodb_adapter", lambda _config: object())
    monkeypatch.setattr(
        main, "DynamoDBRepository", lambda adapter: f"repository-for-{adapter is not None}"
    )

    def fail_init():
        raise AssertionError("init_database must not run in DynamoDB mode")

    monkeypatch.setattr(main, "init_database", fail_init)
    app = FastAPI()
    async with main.lifespan(app):
        assert app.state.dynamodb_repository == "repository-for-True"


@pytest.mark.asyncio
async def test_startup_initializes_sqlite_only_for_local_development(monkeypatch):
    import main

    monkeypatch.setattr(settings, "persistence_backend", "sqlite")
    monkeypatch.setattr(settings, "app_environment", "development")
    calls = {"count": 0}
    monkeypatch.setattr(main, "init_database", lambda: calls.__setitem__("count", calls["count"] + 1))
    app = FastAPI()
    async with main.lifespan(app):
        assert calls["count"] == 1
        assert getattr(app.state, "dynamodb_repository", None) is None


def _dependency_calls(dependant) -> set:
    """Collect every resolver invoked for one route, including nested ones."""
    found = set()
    pending = list(dependant.dependencies)
    while pending:
        current = pending.pop()
        if current.call is not None:
            found.add(current.call)
        pending.extend(current.dependencies)
    return found


# These endpoints intentionally read and write no per-user data. They are still
# authenticated by the /api middleware and bounded for provider cost.
STATELESS_API_PATHS = {
    ("/api/tts/status", "GET"),
    ("/api/tts/speak", "POST"),
    ("/api/try-again/prepare", "POST"),
    ("/api/try-again/evaluate", "POST"),
    ("/api/social/scenarios", "GET"),
    ("/api/group-discussion/topics", "GET"),
    ("/api/project-defense/panels", "GET"),
    ("/api/honsla/languages", "GET"),
    ("/api/presentation/generate-slide-script", "POST"),
}


def test_every_api_route_is_authenticated_and_owner_scoped():
    """No user-data route may reach storage without a verified owner."""
    import main
    from app.aadhar_persistence import get_aadhar_persistence
    from app.auth import is_protected_api_path
    from app.dialogue_persistence import dialogue_persistence_factory
    from app.dynamodb_dependencies import get_current_user, get_dynamodb_repository
    from app.honsla_persistence import get_honsla_persistence
    from app.interview_persistence import get_interview_persistence
    from app.owner_persistence import get_owner_persistence
    from app.tark_persistence import get_tark_persistence

    owner_scoped_resolvers = {
        get_owner_persistence,
        dialogue_persistence_factory,
        get_interview_persistence,
        get_tark_persistence,
        get_aadhar_persistence,
        get_honsla_persistence,
        get_current_user,
        get_dynamodb_repository,
    }

    public_paths = {"/health"}
    unscoped: list[str] = []
    unprotected: list[str] = []
    checked = 0

    for route in main.app.routes:
        path = getattr(route, "path", "")
        methods = getattr(route, "methods", set()) or set()
        dependant = getattr(route, "dependant", None)
        if dependant is None:
            continue
        if path in public_paths:
            continue
        if not is_protected_api_path(path):
            unprotected.append(path)
            continue
        for method in sorted(methods - {"HEAD", "OPTIONS"}):
            if (path, method) in STATELESS_API_PATHS:
                continue
            checked += 1
            if not (_dependency_calls(dependant) & owner_scoped_resolvers):
                unscoped.append(f"{method} {path}")

    assert unprotected == [], f"Routes outside the /api auth boundary: {unprotected}"
    assert unscoped == [], f"Routes that never resolve a verified owner: {unscoped}"
    # Guard against the assertions passing because nothing was inspected.
    assert checked > 25
