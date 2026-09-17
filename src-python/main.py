"""English Coach FastAPI backend and security boundary."""

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse

from app.auth import ApiAuthenticationMiddleware, SupabaseAuthenticator, SupabaseJWTVerifier
from app.config import settings
from app.dynamodb_client import create_dynamodb_adapter
from app.dynamodb_repository import DynamoDBRepository
from app.init_db import init_database
from app.routes.conversation import router as conversation_router
from app.routes.feedback import router as feedback_router
from app.routes.fundamentals import router as fundamentals_router
from app.routes.group_discussion import router as group_discussion_router
from app.routes.home import router as home_router
from app.routes.honsla import router as honsla_router
from app.routes.interview import router as interview_router
from app.routes.presentation import router as presentation_router
from app.routes.profile import router as profile_router
from app.routes.progress import router as progress_router
from app.routes.project_defense import router as project_defense_router
from app.routes.resume_interview import router as resume_interview_router

from app.routes.social import router as social_router
from app.routes.telemetry import router as telemetry_router
from app.routes.try_again import router as try_again_router
from app.routes.tts import router as tts_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Validate the production security boundary before serving requests."""
    settings.validate_persistence_configuration()
    if not settings.is_development:
        settings.validate_auth_configuration()
    backend = settings.persistence_backend.strip().lower()
    if backend == "dynamodb":
        # Fail closed: if the owner-scoped repository cannot be constructed the
        # application refuses to serve rather than falling back to local state.
        app.state.dynamodb_repository = DynamoDBRepository(
            create_dynamodb_adapter(settings)
        )
    elif settings.is_development:
        # SQLite exists only as a local development convenience. Production is
        # validated above to require DynamoDB, so this never runs there.
        init_database()
    yield


docs_enabled = settings.is_development
app = FastAPI(
    title="English Coach Backend",
    version="0.1.0",
    description="Personal AI English & Interview Coach - Backend API",
    lifespan=lifespan,
    docs_url="/docs" if docs_enabled else None,
    redoc_url="/redoc" if docs_enabled else None,
    openapi_url="/openapi.json" if docs_enabled else None,
)
app.state.authenticator = SupabaseAuthenticator(
    SupabaseJWTVerifier(
        issuer=settings.supabase_jwt_issuer,
        jwks_url=settings.supabase_jwks_url,
        audience=settings.supabase_jwt_audience,
        cache_ttl_seconds=settings.supabase_jwks_cache_ttl_seconds,
        fetch_timeout_seconds=settings.supabase_jwks_fetch_timeout_seconds,
        leeway_seconds=settings.supabase_jwt_leeway_seconds,
    )
)


@app.middleware("http")
async def limit_audio_message_body(request: Request, call_next):
    """Bound selected multipart ingress before Starlette parses/spools uploads."""
    limits = {
        "/api/interview/message": (settings.interview_max_audio_bytes, "Interview"),
        "/api/project-defense/message": (settings.tark_max_audio_bytes, "Tark"),
        "/api/fundamentals/message": (settings.fundamentals_max_audio_bytes, "Fundamentals"),
        "/api/honsla/message": (settings.honsla_max_audio_bytes, "Honsla"),
    }
    configured = limits.get(request.url.path) if request.method == "POST" else None
    if configured:
        max_audio_bytes, label = configured
        # Multipart framing and identifiers need a small allowance above the
        # exact file limit enforced again inside each route.
        body_limit = max_audio_bytes + (1024 * 1024)
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > body_limit:
                    return JSONResponse(
                        status_code=413,
                        content={"detail": f"{label} message body exceeds the configured size limit."},
                    )
            except ValueError:
                pass
        chunks = []
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > body_limit:
                return JSONResponse(
                    status_code=413,
                    content={"detail": f"{label} message body exceeds the configured size limit."},
                )
            chunks.append(chunk)
        request._body = b"".join(chunks)
    return await call_next(request)


# Middleware executes in reverse registration order. CORS is therefore
# outermost (including on 401s), and authentication runs before body buffering.
app.add_middleware(ApiAuthenticationMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID", "X-Session-Capability"],
)


@app.get("/health")
async def health_check():
    """Public liveness endpoint that exposes no tenant or dependency data."""
    return {
        "status": "ok",
        "message": "Vighnai backend is running",
        "version": "0.1.0",
    }


# Every operation registered by these routers is protected by the exact /api
# middleware boundary above; no broad prefix exemptions are permitted.
app.include_router(conversation_router)
app.include_router(feedback_router)
app.include_router(try_again_router)
app.include_router(home_router)
app.include_router(progress_router)
app.include_router(profile_router)
app.include_router(presentation_router)
app.include_router(resume_interview_router)
app.include_router(interview_router)
app.include_router(fundamentals_router)
app.include_router(tts_router)
app.include_router(social_router)
app.include_router(group_discussion_router)
app.include_router(project_defense_router)
app.include_router(honsla_router)
app.include_router(telemetry_router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.debug,
    )
