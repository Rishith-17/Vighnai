"""
Tests for Interview Practice Engine.
"""

from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.repositories import ProfileRepository
from app.engines.interview import InterviewEngine, INTERVIEW_PHASES, PHASE_INSTRUCTIONS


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


@pytest.fixture
def mock_llm():
    llm = MagicMock()
    llm.chat.return_value = "Tell me about yourself and your background."
    return llm


@pytest.fixture
def engine(db, mock_llm):
    ProfileRepository.create(
        db,
        name="Rishi",
        target_role="Full Stack Developer",
        education="Computer Science, B.Tech",
        career_goal="Senior Engineer at a tech company",
        interview_weaknesses=["behavioral questions", "pressure handling"],
    )
    return InterviewEngine(db=db, llm=mock_llm)


class TestInterviewStart:
    def test_start_creates_session(self, engine):
        result = engine.start_session(difficulty=3)
        assert result["session_id"] is not None
        assert result["phase"] == "introduction"
        assert result["difficulty"] == 3
        assert result["opening_message"] != ""

    def test_start_uses_profile(self, engine):
        engine.start_session()
        prompt = engine._context.system_prompt
        assert "Rishi" in prompt
        assert "Full Stack Developer" in prompt
        assert "behavioral questions" in prompt

    def test_start_with_high_difficulty(self, engine):
        engine.start_session(difficulty=5)
        assert engine._difficulty == 5


class TestInterviewMessages:
    def test_send_message_returns_response(self, engine, mock_llm):
        engine.start_session()
        mock_llm.chat.return_value = "Interesting. What was the biggest challenge in that project?"
        result = engine.send_message("I built a web app using React and Python.")
        assert result["response_text"] == "Interesting. What was the biggest challenge in that project?"
        assert result["turn_count"] == 1

    def test_phase_advances_after_enough_turns(self, engine, mock_llm):
        engine.start_session(difficulty=3)
        mock_llm.chat.return_value = "Next question."
        # Default max turns at difficulty 3 = max(2, 5-3+2) = 4
        for i in range(4):
            engine.send_message(f"Answer {i}")
        assert engine.current_phase != "introduction"

    def test_phase_advances_faster_at_high_difficulty(self, engine, mock_llm):
        engine.start_session(difficulty=5)
        mock_llm.chat.return_value = "Follow up."
        # At difficulty 5: max_turns = max(2, 5-5+2) = 2
        engine.send_message("Answer 1")
        engine.send_message("Answer 2")
        assert engine._current_phase_index >= 1

    def test_transcript_records_phase(self, engine, mock_llm):
        engine.start_session()
        mock_llm.chat.return_value = "Tell me more."
        engine.send_message("I am a developer.")
        transcript = engine._transcript
        for entry in transcript:
            assert "phase" in entry


class TestInterviewEnd:
    def test_end_session_returns_summary(self, engine, mock_llm):
        engine.start_session()
        mock_llm.chat.return_value = "Good answer."
        engine.send_message("My answer")
        result = engine.end_session()
        assert result["session_id"] is not None
        assert result["turn_count"] == 1
        assert len(result["phases_covered"]) >= 1


class TestInterviewPhases:
    def test_all_phases_have_instructions(self):
        for phase in INTERVIEW_PHASES:
            assert phase in PHASE_INSTRUCTIONS

    def test_phase_count(self):
        assert len(INTERVIEW_PHASES) == 8

    def test_current_phase_starts_at_introduction(self, engine):
        engine.start_session()
        assert engine.current_phase == "introduction"
