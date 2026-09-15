"""
Integration tests for fundamentals + slide-content-generation routes.
STT and the engine LLM are mocked; no real API calls.
"""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import main
from app.database import Base, get_db
from app.routes import fundamentals as fund_route
from app.routes import presentation as pres_route


class FundLLM:
    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        return json.dumps({
            "category_scores": {
                "grammar": 55, "pronunciation": 60, "pace": 48,
                "fluency": 45, "vocabulary": 58, "clarity": 52,
            },
            "overall_score": 52,
            "top_actions": ["Reduce fillers", "Slow down", "Fix past tense"],
            "strengths": ["Good vocabulary"],
            "confidence_note": "Use shorter sentences.",
            "summary": "Reasonable, work on fluency.",
            "corrected_examples": [{"you_said": "I go", "better": "I went", "why": "tense"}],
        })


class DeckLLM:
    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        if "NUMBER OF SLIDES" in prompt:
            return json.dumps({
                "title": "AI in Healthcare",
                "slides": [
                    {"index": 1, "title": "Intro", "bullets": ["A", "B"], "script": "Intro script."},
                    {"index": 2, "title": "Uses", "bullets": ["C"], "script": "Uses script."},
                ],
            })
        return json.dumps({"title": "S", "script": "spoken script here", "delivery_tips": ["pause"]})


@pytest.fixture()
def client(monkeypatch):
    from tests._evidence import LONG_SPEECH

    async def fake_transcribe(audio_bytes, filename):
        return "Um, I go there yesterday and it was really good. " + LONG_SPEECH
    # fundamentals route imports transcribe_audio inside the handler
    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", fake_transcribe)

    orig_fund_init = fund_route.FundamentalsEngine.__init__

    def fund_init(self, db, llm=None):
        orig_fund_init(self, db, llm=FundLLM())

    monkeypatch.setattr(fund_route.FundamentalsEngine, "__init__", fund_init)

    # Content generator uses its own LLM
    orig_gen_init = pres_route.SlideContentGenerator.__init__

    def gen_init(self, llm=None):
        orig_gen_init(self, llm=DeckLLM())

    monkeypatch.setattr(pres_route.SlideContentGenerator, "__init__", gen_init)

    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(test_engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    def override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    main.app.dependency_overrides[get_db] = override_db
    test_client = TestClient(main.app)
    try:
        yield test_client
    finally:
        fund_route._active_engines.clear()
        main.app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=test_engine)
        test_engine.dispose()


def test_fundamentals_full_flow(client):
    r = client.post("/api/fundamentals/start")
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    assert "prompt" in r.json()

    files = {"audio": ("rec.webm", b"x" * 3000, "audio/webm")}
    r = client.post("/api/fundamentals/message", files=files, data={"session_id": str(sid)})
    assert r.status_code == 200, r.text
    assert r.json()["user_text"]

    r = client.post(f"/api/fundamentals/{sid}/finish")
    assert r.status_code == 200, r.text
    report = r.json()
    assert report["overall_score"] == 51.6
    assert report["category_scores"]["pronunciation"] is None
    assert "grammar" in report["category_scores"]
    assert len(report["corrected_examples"]) == 1


def test_generate_deck_route(client):
    r = client.post("/api/presentation/generate-deck", json={"topic": "AI in Healthcare", "num_slides": 2, "enrich": False})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["slide_count"] == 2
    assert "artifact_id" in data  # can present against it
    assert data["slides"][0]["script"]


def test_generate_deck_requires_topic(client):
    r = client.post("/api/presentation/generate-deck", json={"topic": "", "num_slides": 3})
    assert r.status_code == 400


def test_generate_slide_script_route(client):
    r = client.post("/api/presentation/generate-slide-script", json={
        "title": "Results", "bullets": ["40% improvement"], "enrich": True,
    })
    assert r.status_code == 200, r.text
    assert r.json()["script"]
