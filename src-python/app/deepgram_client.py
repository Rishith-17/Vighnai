"""
Deepgram Text-to-Speech client (Aura).

Uses the low-cost Aura voice for natural AI speech. Returns audio bytes that
the frontend plays. If Deepgram is unavailable (no key / quota / error), the
caller falls back to free browser TTS, so speech never fully fails.

Endpoint: POST {base}/v1/speak?model=<voice>&encoding=mp3
Header:   Authorization: Token <api_key>
Body:     {"text": "..."}
Returns:  raw audio bytes (MP3)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import httpx

from app.config import settings


# Deepgram caps a single /speak request; keep text within a safe bound.
MAX_TTS_CHARS = 1800


@dataclass
class TTSResult:
    audio_bytes: bytes
    content_type: str = "audio/mpeg"


class DeepgramTTSError(Exception):
    """Raised when Deepgram TTS fails (caller should fall back to browser TTS)."""


class DeepgramClient:
    """Minimal Deepgram Aura TTS client."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        timeout: float = 30.0,
    ):
        self.api_key = api_key or settings.deepgram_api_key
        self.base_url = (base_url or settings.deepgram_base_url).rstrip("/")
        self.model = model or settings.deepgram_tts_model
        self.timeout = timeout

    def available(self) -> bool:
        return bool(self.api_key)

    async def synthesize(self, text: str, model: Optional[str] = None) -> TTSResult:
        """
        Convert text to speech via Deepgram Aura. Returns MP3 audio bytes.
        Raises DeepgramTTSError on any failure.
        """
        if not self.available():
            raise DeepgramTTSError("Deepgram API key not configured.")

        clean = (text or "").strip()
        if not clean:
            raise DeepgramTTSError("Empty text.")
        if len(clean) > MAX_TTS_CHARS:
            clean = clean[:MAX_TTS_CHARS]

        voice = model or self.model
        url = f"{self.base_url}/v1/speak"
        params = {"model": voice, "encoding": "mp3"}

        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(
                    url,
                    params=params,
                    headers={
                        "Authorization": f"Token {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json={"text": clean},
                )
                resp.raise_for_status()
                audio = resp.content
        except httpx.HTTPStatusError as e:
            detail = ""
            try:
                detail = e.response.text[:200]
            except Exception:
                detail = str(e)
            raise DeepgramTTSError(f"Deepgram TTS HTTP {e.response.status_code}: {detail}")
        except Exception as e:
            raise DeepgramTTSError(f"Deepgram TTS failed: {e}")

        if not audio:
            raise DeepgramTTSError("Deepgram returned empty audio.")

        return TTSResult(audio_bytes=audio, content_type="audio/mpeg")
