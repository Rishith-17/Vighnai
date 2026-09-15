"""
Tests for Session Analysis & Feedback Engine.
"""

import json
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.repositories import (
    ProfileRepository,
    SessionRepository,
    SummaryRepository,
    SkillScoreRepository,
    MistakeRepository,
)
from app.engines.analyzer import SessionAnalyzer, SessionFeedback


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


MOCK_ANALYSIS_RESPONSE = json.dumps({
    "important_mistakes": [
        {
            "original": "I am good in programming",
            "correction": "I am good at programming",
            "explanation": "Use 'good at' for skills, not 'good in'",
        },
        {
            "original": "I have went to the store",
            "correction": "I went to the store",
            "explanation": "Simple past: 'went', not 'have went'",
        },
    ],
    "filler_words": ["actually", "basically", "like"],
    "repeated_mistakes": ["preposition errors with 'in' vs 'at'"],
    "confidence_observations": ["Tends to hesitate before complex sentences"],
    "what_improved": ["Good vocabulary range", "Clear pronunciation"],
    "what_needs_work": ["Preposition usage", "Reducing filler words"],
    "strongest_area": "vocabulary",
    "biggest_weakness": "grammar",
    "overall_score": 6.5,
    "skill_scores": {
        "grammar": 5.5,
        "vocabulary": 7.5,
        "fluency": 6.0,
        "clarity": 7.0,
        "confidence": 6.0,
    },
    "recommended_next_practice": "Focus on preposition usage with targeted exercises",
})


@pytest.fixture
def mock_llm():
    llm = MagicMock()
    llm.single_prompt.return_value = MOCK_ANALYSIS_RESPONSE
    return llm


@pytest.fixture
def sample_transcript():
    # Long user turns include the tracked grammar mistakes ("good in", "have went")
    # while providing enough spoken substance to satisfy the completion gate.
    return [
        {"role": "assistant", "text": "Hi! How's your day going?"},
        {"role": "user", "text": (
            "I am good in programming because I have went to many courses over the "
            "last couple of years, and honestly it has become the thing I enjoy the "
            "most when I have some free time to sit down and really focus on it. "
            "When I first started I found it quite intimidating, but little by little "
            "I built up my confidence by finishing small projects and then slightly "
            "bigger ones, and now I genuinely look forward to the challenge each day."
        )},
        {"role": "assistant", "text": "That's great! What kind of programming do you do?"},
        {"role": "user", "text": (
            "I basically like, do web development actually, mostly on the front end "
            "but I have been trying to learn more about the back end too so that I "
            "can build complete applications by myself without always needing help. "
            "I want to understand the whole picture, from the database all the way up "
            "to the interface, because I think that makes me a much more useful and "
            "well-rounded engineer when I am working together as part of a real team."
        )},
        {"role": "assistant", "text": "Interesting! What frameworks do you use?"},
        {"role": "user", "text": (
            "I use React and actually I am also learning Python basically, and I "
            "have been building a small project that connects the two together so I "
            "can practice everything at once and see how the whole system fits. "
            "It has been a brilliant way to learn, because whenever something breaks "
            "I have to figure out exactly which layer is responsible, and that has "
            "taught me more than any tutorial ever did about how software really works."
        )},
    ]


class TestSessionAnalyzer:
    def test_analyze_returns_feedback(self, db, mock_llm, sample_transcript):
        session = SessionRepository.create(db, session_type="conversation", topic="tech")
        SessionRepository.complete(db, session.id, sample_transcript)

        analyzer = SessionAnalyzer(db=db, llm=mock_llm)
        feedback = analyzer.analyze(
            session_id=session.id,
            transcript=sample_transcript,
            session_type="conversation",
            english_level="intermediate",
        )

        assert isinstance(feedback, SessionFeedback)
        assert feedback.overall_score == 6.5
        assert feedback.strongest_area == "vocabulary"
        assert feedback.biggest_weakness == "grammar"
        assert len(feedback.important_mistakes) == 2
        assert feedback.filler_words == ["actually", "basically", "like"]

    def test_analyze_saves_summary_to_db(self, db, mock_llm, sample_transcript):
        session = SessionRepository.create(db, session_type="conversation")
        SessionRepository.complete(db, session.id, sample_transcript)

        analyzer = SessionAnalyzer(db=db, llm=mock_llm)
        analyzer.analyze(session_id=session.id, transcript=sample_transcript)

        # Verify summary was saved
        summary = SummaryRepository.get_by_session(db, session.id)
        assert summary is not None
        assert summary.overall_score == 6.5
        assert summary.strongest_area == "vocabulary"

    def test_analyze_saves_skill_scores(self, db, mock_llm, sample_transcript):
        session = SessionRepository.create(db, session_type="conversation")
        SessionRepository.complete(db, session.id, sample_transcript)

        analyzer = SessionAnalyzer(db=db, llm=mock_llm)
        analyzer.analyze(session_id=session.id, transcript=sample_transcript)

        # Verify skill scores
        grammar_score = SkillScoreRepository.get_latest(db, "grammar")
        assert grammar_score is not None
        assert grammar_score.score == 5.5

        vocab_score = SkillScoreRepository.get_latest(db, "vocabulary")
        assert vocab_score.score == 7.5

    def test_analyze_tracks_mistakes(self, db, mock_llm, sample_transcript):
        session = SessionRepository.create(db, session_type="conversation")
        SessionRepository.complete(db, session.id, sample_transcript)

        analyzer = SessionAnalyzer(db=db, llm=mock_llm)
        analyzer.analyze(session_id=session.id, transcript=sample_transcript)

        # Verify mistakes were tracked
        mistakes = MistakeRepository.get_unresolved(db)
        assert len(mistakes) == 2
        assert any("good in" in m.original_text for m in mistakes)

    def test_analyze_empty_transcript(self, db, mock_llm):
        session = SessionRepository.create(db, session_type="conversation")
        analyzer = SessionAnalyzer(db=db, llm=mock_llm)
        feedback = analyzer.analyze(session_id=session.id, transcript=[])

        assert feedback.overall_score == 0.0
        assert feedback.important_mistakes == []
        mock_llm.single_prompt.assert_not_called()

    def test_analyze_handles_malformed_json(self, db, sample_transcript):
        session = SessionRepository.create(db, session_type="conversation")
        SessionRepository.complete(db, session.id, sample_transcript)

        bad_llm = MagicMock()
        bad_llm.single_prompt.return_value = "This is not valid JSON at all"

        analyzer = SessionAnalyzer(db=db, llm=bad_llm)
        feedback = analyzer.analyze(session_id=session.id, transcript=sample_transcript)

        # Should return empty feedback without crashing
        assert feedback.overall_score == 5.0  # default
        assert feedback.important_mistakes == []

    def test_analyze_handles_markdown_wrapped_json(self, db, sample_transcript):
        session = SessionRepository.create(db, session_type="conversation")
        SessionRepository.complete(db, session.id, sample_transcript)

        md_llm = MagicMock()
        md_llm.single_prompt.return_value = f"```json\n{MOCK_ANALYSIS_RESPONSE}\n```"

        analyzer = SessionAnalyzer(db=db, llm=md_llm)
        feedback = analyzer.analyze(session_id=session.id, transcript=sample_transcript)

        assert feedback.overall_score == 6.5
        assert len(feedback.important_mistakes) == 2

    def test_format_transcript(self, db, mock_llm, sample_transcript):
        analyzer = SessionAnalyzer(db=db, llm=mock_llm)
        text = analyzer._format_transcript(sample_transcript)

        assert "USER:" in text
        assert "COACH:" in text
        assert "good in programming" in text

    def test_repeated_analysis_increments_mistake_frequency(self, db, mock_llm, sample_transcript):
        session1 = SessionRepository.create(db, session_type="conversation")
        SessionRepository.complete(db, session1.id, sample_transcript)

        session2 = SessionRepository.create(db, session_type="conversation")
        SessionRepository.complete(db, session2.id, sample_transcript)

        analyzer = SessionAnalyzer(db=db, llm=mock_llm)
        analyzer.analyze(session_id=session1.id, transcript=sample_transcript)
        analyzer.analyze(session_id=session2.id, transcript=sample_transcript)

        # Mistake frequency should be 2
        mistakes = MistakeRepository.get_unresolved(db)
        high_freq = [m for m in mistakes if m.frequency >= 2]
        assert len(high_freq) == 2
