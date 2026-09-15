"""
Text-to-Speech API route.

Returns base64-encoded audio for a given text using Deepgram Aura.
The frontend plays this audio; if this endpoint fails (no key/quota), the
frontend falls back to free browser TTS.
"""

import base64

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.deepgram_client import DeepgramClient, DeepgramTTSError

router = APIRouter(prefix="/api/tts", tags=["tts"])


class SpeakRequest(BaseModel):
    """Synthesis input is bounded so one caller cannot drive unbounded provider cost."""

    text: str = Field(max_length=2000)
    voice: str | None = Field(default=None, max_length=60)


@router.get("/status")
def tts_status():
    """Tell the frontend whether backend TTS (Deepgram) is available."""
    client = DeepgramClient()
    return {"available": client.available(), "provider": "deepgram", "model": client.model}


@router.post("/speak")
async def speak(request: SpeakRequest):
    """
    Synthesize speech for the given text.

    Returns {audio_base64, content_type} on success, or {audio_base64: "",
    fallback: true} if Deepgram is unavailable — signalling the client to use
    browser TTS instead.
    """
    text = (request.text or "").strip()
    if not text:
        return {"audio_base64": "", "content_type": "", "fallback": True}

    client = DeepgramClient()
    if not client.available():
        return {"audio_base64": "", "content_type": "", "fallback": True}

    try:
        result = await client.synthesize(text, model=request.voice)
    except DeepgramTTSError:
        # Graceful: let the frontend fall back to browser TTS.
        return {"audio_base64": "", "content_type": "", "fallback": True}

    return {
        "audio_base64": base64.b64encode(result.audio_bytes).decode("ascii"),
        "content_type": result.content_type,
        "fallback": False,
    }
