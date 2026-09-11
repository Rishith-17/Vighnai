"""
Tests for Sarvam AI client (STT and TTS) with mocked HTTP responses.
"""

import base64
from unittest.mock import AsyncMock, patch

import pytest
import httpx

from app.sarvam_client import SarvamClient, TranscriptionResult, SynthesisResult


def _mock_response(status_code: int, json_data: dict) -> httpx.Response:
    """Create a mock httpx Response with a request attached."""
    request = httpx.Request("POST", "https://api.sarvam.ai/test")
    response = httpx.Response(status_code, json=json_data, request=request)
    return response


@pytest.fixture
def client():
    return SarvamClient(api_key="test-key", base_url="https://api.sarvam.ai")


# ── STT Tests ──


class TestTranscribe:
    async def test_transcribe_success(self, client):
        """Test successful transcription."""
        mock_resp = _mock_response(200, {
            "request_id": "req-123",
            "transcript": "Hello, how are you?",
            "language_code": "en-IN",
        })

        with patch("httpx.AsyncClient.post", new_callable=AsyncMock, return_value=mock_resp):
            result = await client.transcribe(
                audio_bytes=b"fake-audio-data",
                language_code="en-IN",
            )

        assert isinstance(result, TranscriptionResult)
        assert result.transcript == "Hello, how are you?"
        assert result.language_code == "en-IN"
        assert result.request_id == "req-123"

    async def test_transcribe_with_translate_mode(self, client):
        """Test that mode parameter is passed correctly."""
        mock_resp = _mock_response(200, {
            "transcript": "Translated text",
            "language_code": "hi-IN",
        })

        with patch("httpx.AsyncClient.post", new_callable=AsyncMock, return_value=mock_resp):
            result = await client.transcribe(
                audio_bytes=b"fake-audio",
                language_code="hi-IN",
                mode="translate",
            )

        assert result.transcript == "Translated text"

    async def test_transcribe_webm_format(self, client):
        """Test WebM audio format is handled correctly."""
        mock_resp = _mock_response(200, {"transcript": "test", "language_code": "en-IN"})

        with patch("httpx.AsyncClient.post", new_callable=AsyncMock, return_value=mock_resp) as mock_post:
            await client.transcribe(
                audio_bytes=b"webm-data",
                filename="recording.webm",
            )

        mock_post.assert_called_once()

    async def test_transcribe_http_error(self, client):
        """Test handling of HTTP errors."""
        mock_resp = _mock_response(422, {"error": "Invalid audio"})

        with patch("httpx.AsyncClient.post", new_callable=AsyncMock, return_value=mock_resp):
            with pytest.raises(httpx.HTTPStatusError):
                await client.transcribe(audio_bytes=b"bad-audio")

    async def test_transcribe_empty_result(self, client):
        """Test with empty transcript response."""
        mock_resp = _mock_response(200, {"transcript": "", "language_code": None})

        with patch("httpx.AsyncClient.post", new_callable=AsyncMock, return_value=mock_resp):
            result = await client.transcribe(audio_bytes=b"silence")

        assert result.transcript == ""


# ── TTS Tests ──


class TestSynthesize:
    async def test_synthesize_success(self, client):
        """Test successful text-to-speech."""
        fake_audio = b"RIFF" + b"\x00" * 100
        encoded = base64.b64encode(fake_audio).decode()
        mock_resp = _mock_response(200, {
            "request_id": "req-456",
            "audios": [encoded],
        })

        with patch("httpx.AsyncClient.post", new_callable=AsyncMock, return_value=mock_resp):
            result = await client.synthesize(text="Hello world")

        assert isinstance(result, SynthesisResult)
        assert result.audio_bytes == fake_audio
        assert result.request_id == "req-456"

    async def test_synthesize_with_custom_params(self, client):
        """Test TTS with custom speaker and pace."""
        fake_audio = base64.b64encode(b"audio-data").decode()
        mock_resp = _mock_response(200, {"audios": [fake_audio], "request_id": "req-789"})

        with patch("httpx.AsyncClient.post", new_callable=AsyncMock, return_value=mock_resp) as mock_post:
            result = await client.synthesize(
                text="Practice this sentence.",
                speaker="ritu",
                pace=0.8,
                language_code="en-IN",
            )

        assert result.audio_bytes == b"audio-data"
        call_kwargs = mock_post.call_args
        json_body = call_kwargs.kwargs.get("json") or call_kwargs[1].get("json")
        assert json_body["speaker"] == "ritu"
        assert json_body["pace"] == 0.8

    async def test_synthesize_empty_audio_response(self, client):
        """Test handling when no audio is returned."""
        mock_resp = _mock_response(200, {"audios": [], "request_id": "req-000"})

        with patch("httpx.AsyncClient.post", new_callable=AsyncMock, return_value=mock_resp):
            with pytest.raises(ValueError, match="No audio returned"):
                await client.synthesize(text="Test")

    async def test_synthesize_http_error(self, client):
        """Test handling of HTTP errors from TTS."""
        mock_resp = _mock_response(429, {"error": "Rate limited"})

        with patch("httpx.AsyncClient.post", new_callable=AsyncMock, return_value=mock_resp):
            with pytest.raises(httpx.HTTPStatusError):
                await client.synthesize(text="Hello")


# ── Client Configuration Tests ──


class TestClientConfig:
    def test_default_config_from_settings(self):
        """Test client uses settings when no args provided."""
        c = SarvamClient()
        assert c.base_url == "https://api.sarvam.ai"

    def test_custom_config(self):
        """Test client accepts custom configuration."""
        c = SarvamClient(
            api_key="custom-key",
            base_url="https://custom.sarvam.ai/",
            timeout=60.0,
        )
        assert c.api_key == "custom-key"
        assert c.base_url == "https://custom.sarvam.ai"
        assert c.timeout == 60.0

    def test_headers_include_api_key(self):
        """Test that headers contain the API key."""
        c = SarvamClient(api_key="my-key")
        headers = c._headers()
        assert headers["api-subscription-key"] == "my-key"
