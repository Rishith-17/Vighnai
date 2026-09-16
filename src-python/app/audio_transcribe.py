"""
Shared audio transcription with automatic chunking for long recordings.

Sarvam's real-time STT rejects audio longer than 30 seconds. Presentation
delivery and interview answers routinely exceed that, so:

1. Try a direct transcription first (fast path for short clips).
2. If Sarvam rejects it for exceeding the 30s limit, split the audio into
   <=25s WAV chunks with ffmpeg and transcribe each, joining the results.

A genuinely unreadable/empty clip yields an empty transcript (soft fail) so
the session continues. Real service errors surface as HTTP 502.
"""

from __future__ import annotations

import httpx
from fastapi import HTTPException

from app.sarvam_client import SarvamClient
from app.audio_utils import to_wav_chunks, ffmpeg_available


def _is_too_long_error(resp_text: str) -> bool:
    low = resp_text.lower()
    return "exceeds the maximum limit" in low or "30 second" in low


def is_meaningful_utterance(text: str) -> bool:
    """
    True if a transcript looks like a real spoken utterance (not silence/noise).

    Rejects empty strings, pure punctuation, and single stray characters that
    STT sometimes emits from background noise.
    """
    import re

    if not text:
        return False
    cleaned = text.strip()
    # ``str.isalpha`` is Unicode-aware, unlike the former ASCII-only regex.
    # This accepts meaningful Indic-script speech while still rejecting symbols,
    # digits, and one-character noise artifacts.
    letters = [character for character in cleaned if character.isalpha()]
    return len(letters) >= 2


async def transcribe_audio(
    audio_bytes: bytes,
    filename: str,
    language_code: str = "en-IN",
) -> str:
    """Transcribe audio with Sarvam, preserving the caller's validated language."""
    if not audio_bytes:
        return ""

    sarvam = SarvamClient()

    # Recognizers are far more accurate on clean 16 kHz mono PCM than on raw
    # 48 kHz browser WebM/Opus, especially with background noise. Convert once
    # up front; if ffmpeg is unavailable we fall back to the original bytes.
    src_ext = "webm" if filename.endswith(".webm") else (filename.rsplit(".", 1)[-1] if "." in filename else "webm")
    from app.audio_utils import to_clean_wav

    cleaned = to_clean_wav(audio_bytes, src_ext=src_ext)
    stt_bytes = cleaned if cleaned else audio_bytes
    stt_filename = "audio.wav" if cleaned else filename

    # ── Fast path: try the whole clip directly ──
    try:
        stt = await sarvam.transcribe(
            audio_bytes=stt_bytes,
            language_code=language_code,
            filename=stt_filename,
        )
        return stt.transcript or ""
    except httpx.HTTPStatusError as e:
        body = e.response.text or ""
        if e.response.status_code == 400 and _is_too_long_error(body):
            # Fall through to chunked transcription below.
            pass
        elif e.response.status_code == 400:
            # Unreadable/short audio → soft fail
            return ""
        else:
            detail = _error_detail(e)
            raise HTTPException(status_code=502, detail=f"Speech service error: {detail}")
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Speech service error: {e}")

    # ── Chunked path: audio exceeded 30s (chunker re-cleans from the original) ──
    if not ffmpeg_available():
        raise HTTPException(
            status_code=413,
            detail="Recording is longer than 30 seconds. Please record shorter segments.",
        )

    chunks = to_wav_chunks(audio_bytes, src_ext=src_ext)
    if not chunks:
        raise HTTPException(
            status_code=413,
            detail="Recording is too long to process. Please record shorter segments.",
        )

    transcripts: list[str] = []
    for i, chunk in enumerate(chunks):
        try:
            stt = await sarvam.transcribe(
                audio_bytes=chunk,
                language_code=language_code,
                filename=f"chunk_{i}.wav",
            )
            if stt.transcript:
                transcripts.append(stt.transcript.strip())
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 400:
                # Skip an unreadable chunk, keep the rest
                continue
            detail = _error_detail(e)
            raise HTTPException(status_code=502, detail=f"Speech service error: {detail}")
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"Speech service error: {e}")

    return " ".join(t for t in transcripts if t).strip()


def _error_detail(e: httpx.HTTPStatusError) -> str:
    try:
        return e.response.json().get("error", {}).get("message", "") or e.response.text[:200]
    except Exception:
        return e.response.text[:200] if e.response is not None else str(e)
