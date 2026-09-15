"""Security-boundary tests for Supabase JWT authentication."""

from __future__ import annotations

import json
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

import main
from app.auth import (
    ApiAuthenticationMiddleware,
    AuthenticationError,
    SupabaseAuthenticator,
    SupabaseJWTVerifier,
    UserContext,
    is_protected_api_path,
)

ISSUER = "https://project.supabase.co/auth/v1"
AUDIENCE = "authenticated"
ORIGIN = "https://app.example.com"


def _key_material(kid: str = "key-1"):
    private_key = ec.generate_private_key(ec.SECP256R1())
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(private_key.public_key()))
    jwk.update({"kid": kid, "alg": "ES256", "use": "sig"})
    return private_key, jwk


def _token(private_key, *, kid="key-1", **claim_overrides):
    now = int(time.time())
    claims = {
        "sub": "user-123",
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + 300,
        "email": "user@example.com",
        **claim_overrides,
    }
    return jwt.encode(claims, private_key, algorithm="ES256", headers={"kid": kid})


def _verifier(jwk, calls):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={"keys": [jwk]})

    return SupabaseJWTVerifier(
        issuer=ISSUER,
        jwks_url=f"{ISSUER}/.well-known/jwks.json",
        audience=AUDIENCE,
        cache_ttl_seconds=300,
        leeway_seconds=0,
        transport=httpx.MockTransport(handler),
    )


def _secured_app(authenticator) -> FastAPI:
    app = FastAPI()
    app.state.authenticator = authenticator

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/api/whoami")
    async def whoami(request: Request):
        return {"user_id": request.state.current_user.user_id}

    app.add_middleware(ApiAuthenticationMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[ORIGIN],
        allow_credentials=True,
        allow_methods=["GET", "OPTIONS"],
        allow_headers=["Authorization"],
    )
    return app


@pytest.mark.asyncio
async def test_verifier_accepts_es256_and_reuses_bounded_jwks_cache():
    private_key, jwk = _key_material()
    calls: list[str] = []
    verifier = _verifier(jwk, calls)

    first = await verifier.verify(_token(private_key))
    second = await verifier.verify(_token(private_key))

    assert first == second == UserContext(user_id="user-123", email="user@example.com")
    assert calls == [f"{ISSUER}/.well-known/jwks.json"]


@pytest.mark.asyncio
async def test_unknown_kid_forces_only_one_refresh_within_cache_ttl():
    private_key, jwk = _key_material("known-key")
    calls: list[str] = []
    verifier = _verifier(jwk, calls)
    unknown_token = _token(private_key, kid="unknown-key")

    with pytest.raises(AuthenticationError):
        await verifier.verify(unknown_token)
    with pytest.raises(AuthenticationError):
        await verifier.verify(unknown_token)
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "claim_overrides",
    [
        {"iss": "https://attacker.example/auth/v1"},
        {"aud": "service_role"},
        {"exp": 1},
        {"sub": ""},
    ],
)
async def test_verifier_rejects_invalid_required_claims(claim_overrides):
    private_key, jwk = _key_material()
    verifier = _verifier(jwk, [])

    with pytest.raises(AuthenticationError):
        await verifier.verify(_token(private_key, **claim_overrides))


@pytest.mark.asyncio
async def test_verifier_rejects_non_es256_before_fetching_keys():
    calls: list[str] = []
    _private_key, jwk = _key_material()
    verifier = _verifier(jwk, calls)
    token = jwt.encode(
        {"sub": "user-123", "iss": ISSUER, "aud": AUDIENCE, "exp": int(time.time()) + 300},
        "not-a-real-account-secret",
        algorithm="HS256",
        headers={"kid": "key-1"},
    )

    with pytest.raises(AuthenticationError):
        await verifier.verify(token)
    assert calls == []


def test_api_boundary_is_fail_closed_cors_readable_and_preflight_safe():
    private_key, jwk = _key_material()
    calls: list[str] = []
    client = TestClient(_secured_app(SupabaseAuthenticator(_verifier(jwk, calls))))

    health = client.get("/health")
    missing = client.get("/api/whoami", headers={"Origin": ORIGIN})
    valid = client.get(
        "/api/whoami",
        headers={"Origin": ORIGIN, "Authorization": f"Bearer {_token(private_key)}"},
    )
    preflight = client.options(
        "/api/whoami",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )

    assert health.status_code == 200
    assert missing.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert missing.headers["access-control-allow-origin"] == ORIGIN
    assert valid.status_code == 200 and valid.json() == {"user_id": "user-123"}
    assert preflight.status_code == 200


def test_account_authorization_cannot_be_reused_as_session_capability():
    from app.routes.interview import _capability_token as interview_capability
    from app.routes.project_defense import _capability_token as tark_capability

    assert interview_capability(None) == ""
    assert tark_capability(None) == ""


def test_route_inventory_and_middleware_order_cover_every_api_operation():
    paths = {
        route.path
        for route in main.app.routes
        if hasattr(route, "methods") and route.path.startswith("/")
    }
    api_paths = {path for path in paths if path.startswith("/api")}

    assert api_paths
    assert all(is_protected_api_path(path) for path in api_paths)
    assert {path for path in paths if not path.startswith("/api")} <= {
        "/health", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"
    }
    middleware = [item.cls for item in main.app.user_middleware]
    assert middleware[0] is CORSMiddleware
    assert middleware[1] is ApiAuthenticationMiddleware
