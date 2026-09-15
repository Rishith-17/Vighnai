"""
Tests for Confidence Practice Engine.
"""

import json
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.repositories import ProfileRepository
from app.engines.confidence import ConfidenceEngine, CHALLENGES


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = TestSession()
    try:
        yield session
    finally:
        session.close()


MOCK_CONFIDENCE_ANALYSIS = json.dumps({
    "filler_words_found": ["basically", "like"],
    "filler_count": 2,
    "weak_phrases": [
        {"original": "I think maybe I can", "stronger": "I can"}
    ],
    "confidence_score": 6.5,
    "delivery_notes": ["Good structure but uses hedging language"],
    "one_improvement": "Replace 'I think maybe' with direct statements like 'I believe' or just state the fact.",
    "encouragement": "Your content was solid — the ideas are there, just deliver them more directly.",
})


@pytest.fixture
def mock_llm():
    llm = MagicMock()
    llm.single_prompt.return_value = MOCK_CONFIDENCE_ANALYSIS
    return llm


@pytest.fixture
def engine(db, mock_llm):
    ProfileRepository.create(db, name="Rishi")
    return ConfidenceEngine(db=db, llm=mock_llm)


class TestConfidenceStart:
    def test_start_creates_session(self, engine):
        result = engine.start_session(difficulty=3)
        assert result["session_id"] is not None
        assert result["difficulty"] == 3
        assert "challenge" in result
        assert "prompt" in result["challenge"]

    def test_start_picks_challenge_at_difficulty(self, engine):
        result = engine.start_session(difficulty=1)
        # Difficulty 1 challenges are simpler
        assert result["challenge"]["time_hint"] == "30 seconds"


class TestGetChallenge:
    def test_get_challenge_returns_valid_challenge(self, engine):
        engine.start_session()
        challenge = engine.get_challenge(difficulty=4)
        assert "prompt" in challenge
        assert "type" in challenge
        assert "time_hint" in challenge

    def test_get_challenge_resets_attempts(self, engine, mock_llm):
        engine.start_session()
        engine.evaluate_attempt("First attempt")
        engine.get_challenge()
        assert engine._attempts == []


class TestEvaluateAttempt:
    def test_evaluate_returns_analysis(self, engine, mock_llm):
        engine.start_session()
        result = engine.evaluate_attempt("I think maybe I can basically do programming, like, well.")
        assert result["confidence_score"] == 6.5
        assert result["filler_count"] == 2
        assert "basically" in result["filler_words_found"]
        assert len(result["weak_phrases"]) == 1
        assert result["one_improvement"] != ""
        assert result["attempt_number"] == 1

    def test_second_attempt_shows_improvement(self, engine, mock_llm):
        engine.start_session()

        # First attempt: score 6.5
        engine.evaluate_attempt("First try")

        # Second attempt: higher score
        mock_llm.single_prompt.return_value = json.dumps({
            "filler_words_found": [],
            "filler_count": 0,
            "weak_phrases": [],
            "confidence_score": 8.0,
            "delivery_notes": ["Much more direct"],
            "one_improvement": "Great improvement!",
            "encouragement": "Excellent progress.",
        })
        result = engine.evaluate_attempt("Second try, more confident")
        assert result["attempt_number"] == 2
        assert result["improved"] is True

    def test_evaluate_without_challenge_raises(self, db, mock_llm):
        engine = ConfidenceEngine(db=db, llm=mock_llm)
        ProfileRepository.create(db, name="Test")
        with pytest.raises(RuntimeError, match="No active challenge"):
            engine.evaluate_attempt("text")

    def test_evaluate_tracks_transcript(self, engine, mock_llm):
        engine.start_session()
        engine.evaluate_attempt("My response here")
        assert len(engine._transcript) == 2  # user + assistant feedback


class TestConfidenceEnd:
    def test_end_session_returns_summary(self, engine, mock_llm):
        from tests._evidence import LONG_SPEECH
        engine.start_session()
        engine.evaluate_attempt(LONG_SPEECH)
        engine.evaluate_attempt(LONG_SPEECH)
        result = engine.end_session()
        assert result["session_id"] is not None
        assert result["total_attempts"] == 2


class TestChallenges:
    def test_all_difficulties_have_challenges(self):
        for level in range(1, 6):
            assert level in CHALLENGES
            assert len(CHALLENGES[level]) >= 3

    def test_challenge_structure(self):
        for level, challenges in CHALLENGES.items():
            for c in challenges:
                assert "type" in c
                assert "prompt" in c
                assert "time_hint" in c
