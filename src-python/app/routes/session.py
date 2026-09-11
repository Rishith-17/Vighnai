"""
Session management API routes.
"""

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session as DBSession

from app.database import get_db
from app.repositories import SessionRepository

router = APIRouter(prefix="/api/session", tags=["session"])


class StartSessionRequest(BaseModel):
    mode: str = "conversation"
    topic: str = ""


@router.post("/start")
def start_session(request: StartSessionRequest, db: DBSession = Depends(get_db)):
    """Create a new practice session."""
    session = SessionRepository.create(
        db,
        session_type=request.mode,
        topic=request.topic,
    )
    return {"session_id": session.id, "status": "active"}


@router.post("/{session_id}/end")
def end_session(session_id: int, db: DBSession = Depends(get_db)):
    """End a practice session."""
    session = SessionRepository.complete(db, session_id, transcript=[])
    if not session:
        return {"error": "Session not found"}
    return {"session_id": session.id, "status": "completed", "duration_seconds": session.duration_seconds}
