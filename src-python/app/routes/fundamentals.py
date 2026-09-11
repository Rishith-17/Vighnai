"""
Fundamentals Mode API routes.

Free-speech practice focused on grammar, pronunciation, pace, and fluency.

- POST /api/fundamentals/start          → begin a session, return a prompt
- POST /api/fundamentals/message        → a chunk of free speech (audio → STT → analyze)
- POST /api/fundamentals/{id}/finish    → strict fundamentals report
"""

from fastapi import APIRouter, UploadFile, File, Form, Depends, HTTPException
from sqlalchemy.orm import Session as DBSession

from app.database import get_db
from app.engines.fundamentals import FundamentalsEngine

router = APIRouter(prefix="/api/fundamentals", tags=["fundamentals"])

# Active engine instances keyed by session_id
_active_engines: dict[int, FundamentalsEngine] = {}


@router.post("/start")
def start_fundamentals(db: DBSession = Depends(get_db)):
    """Start a fundamentals free-speech session."""
    engine = FundamentalsEngine(db)
    result = engine.start_session()
    _active_engines[result["session_id"]] = engine
    return result


@router.post("/message")
async def fundamentals_message(
    audio: UploadFile = File(...),
    session_id: str = Form(...),
    db: DBSession = Depends(get_db),
):
    """
    Record a chunk of free speech.
    Audio → STT (Sarvam, with chunking) → acoustic analysis (silent, no reply).
    """
    sid = int(session_id) if session_id.isdigit() else None
    engine = _active_engines.get(sid) if sid else None
    if not engine:
        raise HTTPException(status_code=404, detail="Fundamentals session not found.")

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
        # Silence/noise — record nothing, client keeps listening.
        return {"user_text": "", "response_text": "", "audio_base64": "", "recorded": False}

    result = engine.add_speech(user_text, audio_bytes=audio_bytes, src_ext=src_ext)
    result["user_text"] = user_text
    result["response_text"] = ""
    result["audio_base64"] = ""
    return result


@router.post("/{session_id}/finish")
def finish_fundamentals(session_id: int, db: DBSession = Depends(get_db)):
    """Score the session's fundamentals and return the report."""
    engine = _active_engines.pop(session_id, None)
    if not engine:
        raise HTTPException(status_code=404, detail="Fundamentals session not found.")
    return engine.finish()
