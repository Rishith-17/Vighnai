"""Shared test-only identity injection for the production-authenticated app."""

from __future__ import annotations

import pytest

import main
from app.auth import UserContext


class _TestAuthenticator:
    async def authenticate(self, _request):
        return UserContext(user_id="test-user")


@pytest.fixture(autouse=True)
def inject_test_identity_into_main_app():
    """Keep legacy route tests explicit without weakening production auth."""
    sentinel = object()
    original = getattr(main.app.state, "authenticator", sentinel)
    main.app.state.authenticator = _TestAuthenticator()
    try:
        yield
    finally:
        if original is sentinel:
            delattr(main.app.state, "authenticator")
        else:
            main.app.state.authenticator = original
