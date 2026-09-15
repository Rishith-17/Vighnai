"""
Tests for the FundamentalsEngine — uses a fake LLM.
"""

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Session as SessionModel  # noqa: F401
from app.repositories import StrictReportRepository, SkillScoreRepository
from app.engines.fundamentals import FundamentalsEngine


class FakeLLM:
    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        return json.dumps({
            "category_scores": {
                "grammar": 55, "pronunciation": 60, "pace": 48,
                "fluency": 45, "vocabulary": 58, "clarity": 52,
            },
            "overall_score": 52,
            "top_actions": ["Reduce filler words", "Slow down slightly", "Use past tense correctly"],
            "strengths": ["Good vocabulary range"],
            "confidence_note": "Speak in shorter, complete sentences to sound clearer.",
            "summary": "A reasonable attempt with fluency and grammar to work on.",
            "corrected_examples": [
                {"you_said": "I go there yesterday", "better": "I went there yesterday", "why": "past tense"},
            ],
        })


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(bind=engine)
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()


def test_fundamentals_flow(db):
    engine = FundamentalsEngine(db, llm=FakeLLM())

    start = engine.start_session()
    assert "prompt" in start
    assert start["session_id"] is not None

    # Free-speech segments with enough substance to clear the evidence threshold
    # (no real audio → transcript-only analysis).
    from tests._evidence import LONG_SPEECH
    engine.add_speech("Um, so I go there yesterday and it was, like, really good.")
    r = engine.add_speech(LONG_SPEECH)
    assert r["word_count"] > 0

    report = engine.finish()
    assert report["overall_score"] == 51.6
    assert report["category_scores"]["pronunciation"] is None
    assert "grammar" in report["category_scores"]
    assert "pronunciation" in report["category_scores"]
    assert "pace" in report["category_scores"]
    assert len(report["corrected_examples"]) == 1
    assert "metrics" in report
    assert report["metrics"]["word_count"] > 0

    # Persisted as a strict report + skill scores under 'english' category
    stored = StrictReportRepository.get_by_session(db, engine.session_id)
    assert stored is not None
    assert stored.mode == "fundamentals"

    latest = SkillScoreRepository.get_all_latest(db)
    names = {s.skill_name for s in latest}
    assert "grammar" in names
    assert "fundamentals_overall" in names


def test_metrics_capture_fillers(db):
    engine = FundamentalsEngine(db, llm=FakeLLM())
    engine.start_session()
    from tests._evidence import LONG_SPEECH
    engine.add_speech(
        "um uh like basically you know I mean this is the thing " + LONG_SPEECH
    )
    report = engine.finish()
    # Fillers should have been counted in the aggregate metrics
    assert report["metrics"]["filler_count"] >= 4
