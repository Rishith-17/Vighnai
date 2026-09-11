"""
Conversation API routes.
Handles the voice interaction pipeline: Audio → STT → LLM → TTS → Audio
"""

import base64
from typing import Optional

from fastapi import APIRouter, UploadFile, File, Form, Depends, HTTPException
from sqlalchemy.orm import Session as DBSession

from app.database import get_db
from app.sarvam_client import SarvamClient
from app.llm_client import LLMClient
from app.engines.conversation import ConversationEngine

router = APIRouter(prefix="/api/conversation", tags=["conversation"])

# Active engine instances (keyed by session_id)
_active_engines: dict[int, ConversationEngine] = {}


@router.post("/start")
def start_conversation(
    topic: str = "",
    difficulty: int = 3,
    db: DBSession = Depends(get_db),
):
    """Start a new conversation session with the AI coach."""
    engine = ConversationEngine(db)
    result = engine.start_session(topic=topic, difficulty=difficulty)

    # Store engine for ongoing conversation
    _active_engines[result["session_id"]] = engine

    return result


@router.post("/message")
async def handle_message(
    audio: UploadFile = File(...),
    session_id: Optional[str] = Form(default=None),
    mode: str = Form(default="conversation"),
    db: DBSession = Depends(get_db),
):
    """
    Process a voice message through the full pipeline:
    1. STT (Sarvam) — transcribe user audio
    2. LLM (Conversation Engine) — generate contextual AI response
    3. TTS (Sarvam) — synthesize AI speech

    Returns JSON with user_text, response_text, and audio_base64.
    """
    # Read audio bytes
    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file")

    filename = audio.filename or "recording.webm"

    # 1. Speech-to-Text
    sarvam = SarvamClient()
    try:
        stt_result = await sarvam.transcribe(
            audio_bytes=audio_bytes,
            language_code="en-IN",
            filename=filename,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"STT failed: {str(e)}")

    from app.audio_transcribe import is_meaningful_utterance

    user_text = stt_result.transcript
    if not is_meaningful_utterance(user_text):
        # Silence / background noise / junk — don't respond, let the client re-listen.
        return {"response_text": "", "user_text": "", "audio_base64": ""}

    # 2. Get AI response via conversation engine
    sid = int(session_id) if session_id and session_id.isdigit() else None
    engine = _active_engines.get(sid) if sid else None

    if engine:
        # Use existing conversation context
        result = engine.send_message(user_text)
        response_text = result["response_text"]
    else:
        # Fallback: create a quick engine for this message
        engine = ConversationEngine(db)
        engine.start_session(topic="general")
        if sid:
            _active_engines[sid] = engine
        result = engine.send_message(user_text)
        response_text = result["response_text"]

    # 3. TTS is handled client-side (browser Web Speech API) — no API cost
    return {
        "user_text": user_text,
        "response_text": response_text,
        "audio_base64": "",  # Empty — frontend uses local TTS
    }


@router.post("/{session_id}/end")
def end_conversation(session_id: int, db: DBSession = Depends(get_db)):
    """End a conversation session and get the transcript."""
    engine = _active_engines.pop(session_id, None)
    if engine:
        result = engine.end_session()
        return result
    return {"status": "not_found", "session_id": session_id}
