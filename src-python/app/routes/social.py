"""
Social Confidence API routes.

Roleplay (voice):
- GET  /api/social/scenarios              → scenario catalog
- POST /api/social/roleplay/start         → begin a roleplay
- POST /api/social/roleplay/message       → user's spoken line (audio → STT → reply)
- POST /api/social/roleplay/{id}/end      → charisma report

Advice (no voice):
- POST /api/social/advice                 → structured coaching for a situation
"""

from typing import Optional

from fastapi import APIRouter, UploadFile, File, Form, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session as DBSession

from app.database import get_db
from app.engines.social import SocialEngine, list_social_scenarios

router = APIRouter(prefix="/api/social", tags=["social"])

_active_engines: dict[int, SocialEngine] = {}
# Engines kept alive after end() so "try this moment again" can reuse conversation context.
_ended_engines: dict[int, SocialEngine] = {}


@router.get("/scenarios")
def scenarios():
    return {"scenarios": list_social_scenarios()}


class StartRoleplayRequest(BaseModel):
    scenario: str = "cafe"
    difficulty: int = 3


@router.post("/roleplay/start")
def start_roleplay(request: StartRoleplayRequest, db: DBSession = Depends(get_db)):
    engine = SocialEngine(db)
    result = engine.start_roleplay(scenario=request.scenario, difficulty=request.difficulty)
    _active_engines[result["session_id"]] = engine
    return result


@router.post("/roleplay/message")
async def roleplay_message(
    audio: UploadFile = File(...),
    session_id: str = Form(...),
    db: DBSession = Depends(get_db),
):
    sid = int(session_id) if session_id.isdigit() else None
    engine = _active_engines.get(sid) if sid else None
    if not engine:
        raise HTTPException(status_code=404, detail="Social session not found.")

    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file.")

    filename = audio.filename or "recording.webm"
    src_ext = "webm" if filename.endswith(".webm") else (
        filename.rsplit(".", 1)[-1] if "." in filename else "webm"
    )

    from app.audio_transcribe import transcribe_audio, is_meaningful_utterance
    user_text = await transcribe_audio(audio_bytes, filename)
    if not is_meaningful_utterance(user_text):
        return {"user_text": "", "response_text": "", "audio_base64": ""}

    result = engine.send_message(user_text, audio_bytes=audio_bytes, src_ext=src_ext)
    result["user_text"] = user_text
    result["audio_base64"] = ""
    return result


@router.post("/roleplay/{session_id}/end")
def end_roleplay(session_id: int, db: DBSession = Depends(get_db)):
    engine = _active_engines.pop(session_id, None)
    if not engine:
        raise HTTPException(status_code=404, detail="Social session not found.")
    result = engine.end()
    # Keep the engine parked briefly so "try this moment again" can reuse it for retries.
    _ended_engines[session_id] = engine
    return result


@router.post("/roleplay/{session_id}/moment/retry")
async def retry_moment(
    session_id: int,
    audio: UploadFile = File(...),
    persona_line: str = Form(""),
    original_line: str = Form(""),
    db: DBSession = Depends(get_db),
):
    """Re-practice a single moment: the user speaks a new attempt, we compare it to
    their original line and explain what improved. Uses the parked (ended) engine."""
    engine = _ended_engines.get(session_id) or _active_engines.get(session_id)
    if not engine:
        # Rebuild a bare engine just for the one-shot evaluation.
        engine = SocialEngine(db)

    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file.")

    from app.audio_transcribe import transcribe_audio, is_meaningful_utterance
    new_line = await transcribe_audio(audio_bytes, audio.filename or "recording.webm")
    if not is_meaningful_utterance(new_line):
        return {"user_text": "", "better": False, "improvement_note": "", "skill": ""}

    result = engine.retry_moment(persona_line=persona_line, original_line=original_line, new_line=new_line)
    result["user_text"] = new_line
    return result


@router.get("/progress")
def progress(db: DBSession = Depends(get_db)):
    """Per-skill score history for the social progress dashboard (0-10 scale)."""
    from app.repositories import SkillScoreRepository
    history = SkillScoreRepository.get_history_by_category(
        db, category="communication", session_type="social"
    )
    return {"history": history}


class AdviceRequest(BaseModel):
    situation: str


@router.post("/advice")
def advice(request: AdviceRequest, db: DBSession = Depends(get_db)):
    if not (request.situation or "").strip():
        raise HTTPException(status_code=400, detail="Please describe your situation.")
    engine = SocialEngine(db)
    return engine.advise(request.situation)
