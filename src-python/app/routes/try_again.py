"""
Try Again API routes.
Handles the correction replay and retry comparison flow.
"""

import base64

from fastapi import APIRouter, UploadFile, File, Form, HTTPException
from pydantic import BaseModel, Field

from app.config import settings
from app.sarvam_client import SarvamClient
from app.engines.try_again import TryAgainEngine

router = APIRouter(prefix="/api/try-again", tags=["try-again"])


class CorrectionRequest(BaseModel):
    """Bounded text keeps synthesis and comparison cost predictable per caller."""

    original: str = Field(max_length=2000)
    correction: str = Field(max_length=2000)
    explanation: str = Field(default="", max_length=2000)


@router.post("/prepare")
async def prepare_correction(request: CorrectionRequest):
    """
    Prepare a correction for the try-again flow.
    Returns the correction info and TTS audio of the correct version.
    """
    engine = TryAgainEngine()
    info = engine.get_correction(request.model_dump())

    # Generate TTS for the correction
    audio_base64 = ""
    try:
        sarvam = SarvamClient()
        tts_result = await sarvam.synthesize(
            text=info["tts_text"],
            language_code="en-IN",
            speaker="shubh",
            pace=0.85,  # Slightly slower for clarity
        )
        audio_base64 = base64.b64encode(tts_result.audio_bytes).decode()
    except Exception:
        pass  # TTS failure is non-fatal

    return {
        **info,
        "audio_base64": audio_base64,
    }


@router.post("/evaluate")
async def evaluate_attempt(
    audio: UploadFile = File(...),
    original: str = Form(..., max_length=2000),
    correction: str = Form(..., max_length=2000),
):
    """
    Evaluate the user's retry attempt:
    1. Transcribe their new audio (STT)
    2. Compare with the target correction
    3. Return improvement assessment
    """
    limit = settings.fundamentals_max_audio_bytes
    audio_bytes = await audio.read(limit + 1)
    if len(audio_bytes) > limit:
        raise HTTPException(status_code=413, detail="Audio upload exceeds the configured size limit.")
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file")

    filename = audio.filename or "recording.webm"

    # 1. Transcribe the new attempt
    sarvam = SarvamClient()
    try:
        stt_result = await sarvam.transcribe(
            audio_bytes=audio_bytes,
            language_code="en-IN",
            filename=filename,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"STT failed: {str(e)}")

    new_attempt = stt_result.transcript
    if not new_attempt.strip():
        return {
            "new_attempt": "",
            "improved": False,
            "feedback": "I didn't hear anything. Try speaking again.",
        }

    # 2. Evaluate the attempt
    engine = TryAgainEngine()
    result = engine.evaluate_attempt(
        original=original,
        correction=correction,
        new_attempt=new_attempt,
    )

    return {
        "original": result.original_text,
        "correction": result.correction,
        "new_attempt": result.new_attempt,
        "improved": result.improved,
        "score_before": result.score_before,
        "score_after": result.score_after,
        "feedback": result.feedback,
        "remaining_issues": result.remaining_issues,
    }
