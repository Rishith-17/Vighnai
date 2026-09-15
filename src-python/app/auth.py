"""Supabase JWT authentication for every account-scoped API request."""

from __future__ import annotations

import asyncio
import json
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

import httpx
import jwt
from jwt import PyJWK
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response


_UNAUTHORIZED_DETAIL = "Invalid or missing bearer token."
_UNAVAILABLE_DETAIL = "Authentication service is unavailable."


class AuthenticationError(Exception):
    """Raised when a request does not contain a valid account JWT."""


class AuthenticationUnavailableError(Exception):
    """Raised when JWT verification cannot safely be performed."""


@dataclass(frozen=True, slots=True)
class UserContext:
    """Verified identity fields safe for owner-scoped repository calls."""

    user_id: str
    email: str | None = None
    role: str | None = None
    aal: str | None = None
    session_id: str | None = None


class SupabaseJWTVerifier:
    """Verify ES256 Supabase access tokens with a bounded async JWKS cache."""

    def __init__(
        self,
        *,
        issuer: str,
        jwks_url: str,
        audience: str,
        cache_ttl_seconds: int = 300,
        fetch_timeout_seconds: float = 5.0,
        leeway_seconds: int = 30,
        max_jwks_keys: int = 16,
        max_cached_unknown_kids: int = 64,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._issuer = issuer.rstrip("/")
        self._jwks_url = jwks_url
        self._audience = audience
        self._cache_ttl_seconds = cache_ttl_seconds
        self._fetch_timeout_seconds = fetch_timeout_seconds
        self._leeway_seconds = leeway_seconds
        self._max_jwks_keys = max_jwks_keys
        self._max_cached_unknown_kids = max_cached_unknown_kids
        self._transport = transport
        self._keys: dict[str, Any] = {}
        self._cache_expires_at = 0.0
        self._unknown_kids: OrderedDict[str, float] = OrderedDict()
        self._refresh_lock = asyncio.Lock()

    def _ensure_configured(self) -> None:
        if not self._issuer or not self._jwks_url or not self._audience:
            raise AuthenticationUnavailableError("Supabase JWT verification is not configured.")

    async def _fetch_jwks(self) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(
                timeout=self._fetch_timeout_seconds,
                transport=self._transport,
                follow_redirects=False,
            ) as client:
                response = await client.get(
                    self._jwks_url,
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise AuthenticationUnavailableError("Unable to refresh Supabase signing keys.") from exc

        raw_keys = payload.get("keys") if isinstance(payload, dict) else None
        if not isinstance(raw_keys, list) or not raw_keys or len(raw_keys) > self._max_jwks_keys:
            raise AuthenticationUnavailableError("Supabase returned an invalid JWKS document.")

        parsed: dict[str, Any] = {}
        try:
            for raw_key in raw_keys:
                if not isinstance(raw_key, dict):
                    continue
                kid = raw_key.get("kid")
                if not isinstance(kid, str) or not kid or kid in parsed:
                    continue
                if raw_key.get("kty") != "EC" or raw_key.get("alg") not in (None, "ES256"):
                    continue
                parsed[kid] = PyJWK.from_json(json.dumps(raw_key), algorithm="ES256").key
        except (jwt.PyJWTError, ValueError, TypeError) as exc:
            raise AuthenticationUnavailableError("Supabase returned an invalid signing key.") from exc
        if not parsed:
            raise AuthenticationUnavailableError("Supabase returned no supported signing keys.")
        return parsed

    def _remember_unknown_kid(self, kid: str, expires_at: float) -> None:
        self._unknown_kids[kid] = expires_at
        self._unknown_kids.move_to_end(kid)
        while len(self._unknown_kids) > self._max_cached_unknown_kids:
            self._unknown_kids.popitem(last=False)

    async def _signing_key(self, kid: str) -> Any:
        now = time.monotonic()
        if self._cache_expires_at > now and kid in self._keys:
            return self._keys[kid]
        if self._unknown_kids.get(kid, 0.0) > now:
            raise AuthenticationError

        async with self._refresh_lock:
            now = time.monotonic()
            if self._cache_expires_at > now and kid in self._keys:
                return self._keys[kid]
            if self._unknown_kids.get(kid, 0.0) > now:
                raise AuthenticationError

            # An expired cache is refreshed normally. A fresh cache miss forces
            # exactly one refresh so a newly rotated Supabase key is accepted.
            self._keys = await self._fetch_jwks()
            self._cache_expires_at = time.monotonic() + self._cache_ttl_seconds
            key = self._keys.get(kid)
            if key is None:
                self._remember_unknown_kid(kid, self._cache_expires_at)
                raise AuthenticationError
            return key

    async def verify(self, encoded_token: str) -> UserContext:
        """Return verified identity context without retaining the encoded token."""
        self._ensure_configured()
        try:
            header = jwt.get_unverified_header(encoded_token)
        except jwt.PyJWTError as exc:
            raise AuthenticationError from exc
        if header.get("alg") != "ES256":
            raise AuthenticationError
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise AuthenticationError

        key = await self._signing_key(kid)
        try:
            claims = jwt.decode(
                encoded_token,
                key=key,
                algorithms=["ES256"],
                audience=self._audience,
                issuer=self._issuer,
                leeway=self._leeway_seconds,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise AuthenticationError from exc

        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject.strip():
            raise AuthenticationError

        def optional_string(name: str) -> str | None:
            value = claims.get(name)
            return value if isinstance(value, str) and value else None

        return UserContext(
            user_id=subject,
            email=optional_string("email"),
            role=optional_string("role"),
            aal=optional_string("aal"),
            session_id=optional_string("session_id"),
        )


class SupabaseAuthenticator:
    """Extract and verify a request's account-level Bearer token."""

    def __init__(self, verifier: SupabaseJWTVerifier) -> None:
        self._verifier = verifier

    async def authenticate(self, request: Request) -> UserContext:
        authorization = request.headers.get("authorization", "")
        scheme, separator, token = authorization.partition(" ")
        if not separator or scheme.lower() != "bearer" or not token or token.strip() != token:
            raise AuthenticationError
        return await self._verifier.verify(token)


def is_protected_api_path(path: str) -> bool:
    """Match only the API root and its descendants, never similar prefixes."""
    return path == "/api" or path.startswith("/api/")


class ApiAuthenticationMiddleware(BaseHTTPMiddleware):
    """Fail closed for all API routes while leaving health and preflight public."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if request.method == "OPTIONS" or not is_protected_api_path(request.url.path):
            return await call_next(request)

        authenticator = getattr(request.app.state, "authenticator", None)
        if authenticator is None:
            return JSONResponse(status_code=503, content={"detail": _UNAVAILABLE_DETAIL})
        try:
            current_user = await authenticator.authenticate(request)
        except AuthenticationError:
            return JSONResponse(
                status_code=401,
                content={"detail": _UNAUTHORIZED_DETAIL},
                headers={"WWW-Authenticate": "Bearer"},
            )
        except AuthenticationUnavailableError:
            return JSONResponse(status_code=503, content={"detail": _UNAVAILABLE_DETAIL})

        request.state.current_user = current_user
        return await call_next(request)
