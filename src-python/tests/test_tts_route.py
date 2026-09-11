"""
Tests for the TTS route (Deepgram). The Deepgram client is mocked so no real
API calls happen. We verify success returns base64 audio, and failures/empty
gracefully signal browser-TTS fallback.
"""

import base64

import pytest
from fastapi.testclient import TestClient

import main
from app.routes import tts as tts_route
from app.deepgram_client import TTSResult, DeepgramTTSError


@pytest.fixture()
def client():
    return TestClient(main.app)


def test_speak_returns_audio(client, monkeypatch):
    async def fake_synth(self, text, model=None):
        return TTSResult(audio_bytes=b"FAKE_MP3_BYTES", content_type="audio/mpeg")

    monkeypatch.setattr(tts_route.DeepgramClient, "available", lambda self: True)
    monkeypatch.setattr(tts_route.DeepgramClient, "synthesize", fake_synth)

    r = client.post("/api/tts/speak", json={"text": "Hello world"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["fallback"] is False
    assert data["content_type"] == "audio/mpeg"
    assert base64.b64decode(data["audio_base64"]) == b"FAKE_MP3_BYTES"


def test_speak_empty_text_is_fallback(client):
    r = client.post("/api/tts/speak", json={"text": "   "})
    assert r.status_code == 200
    assert r.json()["fallback"] is True
    assert r.json()["audio_base64"] == ""


def test_speak_no_key_is_fallback(client, monkeypatch):
    monkeypatch.setattr(tts_route.DeepgramClient, "available", lambda self: False)
    r = client.post("/api/tts/speak", json={"text": "Hello"})
    assert r.status_code == 200
    assert r.json()["fallback"] is True


def test_speak_deepgram_error_is_fallback(client, monkeypatch):
    async def boom(self, text, model=None):
        raise DeepgramTTSError("quota exceeded")

    monkeypatch.setattr(tts_route.DeepgramClient, "available", lambda self: True)
    monkeypatch.setattr(tts_route.DeepgramClient, "synthesize", boom)

    r = client.post("/api/tts/speak", json={"text": "Hello"})
    assert r.status_code == 200
    assert r.json()["fallback"] is True


def test_status_endpoint(client, monkeypatch):
    monkeypatch.setattr(tts_route.DeepgramClient, "available", lambda self: True)
    r = client.get("/api/tts/status")
    assert r.status_code == 200
    assert r.json()["available"] is True
    assert r.json()["provider"] == "deepgram"
