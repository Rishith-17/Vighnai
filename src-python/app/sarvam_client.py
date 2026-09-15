"""
Sarvam AI client for Speech-to-Text (Saaras v3) and Text-to-Speech (Bulbul v3).
Async HTTP client using httpx.
"""

import base64
from dataclasses import dataclass
from typing import Optional

import httpx

from app.config import settings


@dataclass
class TranscriptionResult:
    """Result from speech-to-text."""

    transcript: str
    language_code: Optional[str] = None
    request_id: Optional[str] = None


@dataclass
class SynthesisResult:
    """Result from text-to-speech."""

    audio_bytes: bytes  # Raw audio bytes (WAV)
    request_id: Optional[str] = None


class SarvamClient:
    """
    Async client for Sarvam AI Speech APIs.

    STT endpoint: POST /speech-to-text (multipart form, file upload)
    TTS endpoint: POST /text-to-speech (JSON body, returns base64 audio)
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: float = 30.0,
    ):
        self.api_key = api_key or settings.sarvam_api_key
        self.base_url = (base_url or settings.sarvam_base_url).rstrip("/")
        self.timeout = timeout

    def _headers(self) -> dict:
        return {
            "api-subscription-key": self.api_key,
        }

    async def transcribe(
        self,
        audio_bytes: bytes,
        language_code: str = "en-IN",
        model: str = "saaras:v3",
        mode: str = "transcribe",
        filename: str = "audio.wav",
    ) -> TranscriptionResult:
        """
        Transcribe audio to text using Sarvam Saaras.

        Args:
            audio_bytes: Raw audio file bytes (WAV, WebM, MP3, etc.)
            language_code: BCP-47 language code (e.g., 'en-IN', 'unknown')
            model: Model to use ('saaras:v3' recommended)
            mode: Output mode ('transcribe', 'translate', 'verbatim', 'translit', 'codemix')
            filename: Filename hint for the audio format

        Returns:
            TranscriptionResult with transcript text and metadata
        """
        url = f"{self.base_url}/speech-to-text"

        # Determine content type from filename
        content_type = "audio/wav"
        if filename.endswith(".webm"):
            content_type = "audio/webm"
        elif filename.endswith(".mp3"):
            content_type = "audio/mpeg"
        elif filename.endswith(".ogg"):
            content_type = "audio/ogg"

        files = {"file": (filename, audio_bytes, content_type)}
        data = {
            "model": model,
            "language_code": language_code,
        }
        if mode and model == "saaras:v3":
            data["mode"] = mode

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                url,
                headers=self._headers(),
                files=files,
                data=data,
            )
            response.raise_for_status()
            result = response.json()

        return TranscriptionResult(
            transcript=result.get("transcript", ""),
            language_code=result.get("language_code"),
            request_id=result.get("request_id"),
        )

    async def chat_complete(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        max_tokens: int = 1800,
        temperature: float = 0.3,
        response_format: dict[str, object] | None = None,
        disable_reasoning: bool = False,
    ) -> str:
        """Call Sarvam Chat server-side and return only assistant text.

        The UI never receives the Sarvam key. The response parser accepts the
        OpenAI-compatible ``choices`` shape and rejects malformed provider
        payloads instead of persisting them.
        """
        url = f"{self.base_url}/v1/chat/completions"
        payload = {
            "model": model or settings.honsla_sarvam_chat_model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if response_format is not None:
            payload["response_format"] = response_format
        if disable_reasoning:
            # Sarvam's default reasoning mode can use all output tokens before
            # emitting message.content. Honsla needs a compact, parseable result.
            payload["reasoning_effort"] = None
        async with httpx.AsyncClient(timeout=settings.honsla_sarvam_chat_timeout_seconds) as client:
            response = await client.post(
                url,
                headers={**self._headers(), "Content-Type": "application/json"},
                json=payload,
            )
            response.raise_for_status()
            result = response.json()
        choices = result.get("choices") if isinstance(result, dict) else None
        message = choices[0].get("message") if isinstance(choices, list) and choices else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Sarvam Chat returned no usable completion")
        return content.strip()

    async def synthesize(
        self,
        text: str,
        language_code: str = "en-IN",
        model: str = "bulbul:v3",
        speaker: str = "shubh",
        pace: float = 1.0,
        sample_rate: int = 24000,
        output_codec: str = "wav",
    ) -> SynthesisResult:
        """
        Convert text to speech using Sarvam Bulbul.

        Args:
            text: Text to synthesize (max 2500 chars for v3)
            language_code: BCP-47 language code
            model: Model to use ('bulbul:v3' recommended)
            speaker: Voice name (e.g., 'shubh', 'ritu', 'priya', 'aditya')
            pace: Speaking speed (0.5 to 2.0 for v3)
            sample_rate: Audio sample rate in Hz
            output_codec: Output format ('wav', 'mp3', etc.)

        Returns:
            SynthesisResult with raw audio bytes
        """
        url = f"{self.base_url}/text-to-speech"

        payload = {
            "text": text,
            "language_code": language_code,
            "model": model,
            "speaker": speaker,
            "pace": pace,
            "speech_sample_rate": sample_rate,
            "output_audio_codec": output_codec,
        }

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            response = await client.post(
                url,
                headers={**self._headers(), "Content-Type": "application/json"},
                json=payload,
            )
            response.raise_for_status()
            result = response.json()

        # Decode base64 audio
        audios = result.get("audios", [])
        if not audios:
            raise ValueError("No audio returned from Sarvam TTS")

        audio_bytes = base64.b64decode(audios[0])

        return SynthesisResult(
            audio_bytes=audio_bytes,
            request_id=result.get("request_id"),
        )

    async def parse_pdf_page(
        self,
        pdf_bytes: bytes,
        page_number: int = 1,
        sarvam_mode: str = "large",
        filename: str = "document.pdf",
    ) -> str:
        """
        OCR a single PDF page via Sarvam Parse (/parse/parsepdf).

        Returns the parsed page as plain text (HTML tags stripped). Sarvam
        returns a base64-encoded HTML string; we decode and strip it.

        Note: Sarvam Parse currently supports English PDFs. page_number is
        1-based.
        """
        url = f"{self.base_url}/parse/parsepdf"

        files = {"pdf": (filename, pdf_bytes, "application/pdf")}
        data = {
            "page_number": str(page_number),
            "sarvam_mode": sarvam_mode,
            "prompt_caching": "false",
        }

        async with httpx.AsyncClient(timeout=max(self.timeout, 90.0)) as client:
            response = await client.post(
                url,
                headers=self._headers(),
                files=files,
                data=data,
            )
            response.raise_for_status()
            result = response.json()

        output_b64 = result.get("output") or ""
        if not output_b64:
            return ""

        try:
            html = base64.b64decode(output_b64).decode("utf-8", errors="ignore")
        except Exception:
            return ""

        return _strip_html(html)


def _strip_html(html: str) -> str:
    """Strip HTML/XML tags to readable plain text."""
    import re
    import html as html_lib

    if not html:
        return ""
    # Drop script/style blocks
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", html)
    # Turn block-level tags into newlines for readability
    text = re.sub(r"(?i)</(p|div|tr|li|h[1-6]|br)\s*>", "\n", text)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    # Remove all remaining tags
    text = re.sub(r"<[^>]+>", " ", text)
    # Unescape entities
    text = html_lib.unescape(text)
    # Collapse whitespace
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()


# Module-level singleton for convenience
sarvam_client = SarvamClient()
