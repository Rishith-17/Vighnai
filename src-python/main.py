"""
English Coach - Python Backend Sidecar
FastAPI application serving as the AI/coaching engine.
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.init_db import init_database
from app.routes.conversation import router as conversation_router
from app.routes.session import router as session_router
from app.routes.feedback import router as feedback_router
from app.routes.try_again import router as try_again_router
from app.routes.home import router as home_router
from app.routes.progress import router as progress_router
from app.routes.profile import router as profile_router
from app.routes.presentation import router as presentation_router
from app.routes.resume_interview import router as resume_interview_router
from app.routes.fundamentals import router as fundamentals_router
from app.routes.tts import router as tts_router
from app.routes.social import router as social_router
from app.routes.project_defense import router as project_defense_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize database on startup."""
    init_database()
    yield


app = FastAPI(
    title="English Coach Backend",
    version="0.1.0",
    description="Personal AI English & Interview Coach - Backend API",
    lifespan=lifespan,
)

# Allow frontend (Tauri webview) to call our API
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health_check():
    """Health check endpoint for frontend connection verification."""
    return {
        "status": "ok",
        "message": "English Coach backend is running",
        "version": "0.1.0",
    }


# Register API routers
app.include_router(conversation_router)
app.include_router(session_router)
app.include_router(feedback_router)
app.include_router(try_again_router)
app.include_router(home_router)
app.include_router(progress_router)
app.include_router(profile_router)
app.include_router(presentation_router)
app.include_router(resume_interview_router)
app.include_router(fundamentals_router)
app.include_router(tts_router)
app.include_router(social_router)
app.include_router(project_defense_router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "main:app",
        host=settings.host,
        port=settings.port,
        reload=settings.debug,
    )
