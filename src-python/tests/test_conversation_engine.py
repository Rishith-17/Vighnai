"""
Tests for the Conversation Engine.
"""

from unittest.mock import patch, MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.repositories import ProfileRepository
from app.engines.conversation import (
    ConversationEngine,
    DIFFICULTY_LEVELS,
    TOPICS,
    CONVERSATION_SYSTEM_PROMPT,
)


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
    llm.chat.return_value = "That sounds interesting! What do you enjoy most about it?"
    return llm


@pytest.fixture
def engine(db, mock_llm):
    ProfileRepository.create(
        db,
        name="Rishi",
        current_english_level="intermediate",
        interests=["technology", "AI", "gaming"],
        career_goal="Software Engineer",
    )
    return ConversationEngine(db=db, llm=mock_llm)


class TestConversationEngineStart:
    def test_start_session_creates_session(self, engine):
        result = engine.start_session(topic="technology", difficulty=3)
        assert result["session_id"] is not None
        assert result["topic"] == "technology"
        assert result["difficulty"] == 3
        assert result["opening_message"] != ""

    def test_start_session_picks_topic_if_none(self, engine):
        result = engine.start_session()
        assert result["topic"] != ""

    def test_start_session_uses_profile_context(self, engine, mock_llm):
        engine.start_session(topic="work", difficulty=4)
        # Verify the system prompt was set with user context
        context = engine._context
        assert "Rishi" in context.system_prompt
        assert "intermediate" in context.system_prompt
        assert "Advanced" in context.system_prompt

    def test_start_session_calls_llm_for_opening(self, engine, mock_llm):
        engine.start_session(topic="daily life")
        mock_llm.chat.assert_called_once()


class TestConversationEngineMessages:
    def test_send_message_returns_response(self, engine, mock_llm):
        engine.start_session(topic="tech")
        mock_llm.chat.return_value = "That's a great point about AI."
        result = engine.send_message("I think AI is changing everything")
        assert result["response_text"] == "That's a great point about AI."
        assert result["turn_count"] == 1

    def test_send_message_tracks_transcript(self, engine, mock_llm):
        engine.start_session(topic="tech")
        mock_llm.chat.return_value = "Tell me more."
        engine.send_message("Hello there")
        transcript = engine.get_transcript()
        # Should have: AI opening + user message + AI response
        assert len(transcript) == 3
        assert transcript[1]["role"] == "user"
        assert transcript[1]["text"] == "Hello there"
        assert transcript[2]["role"] == "assistant"

    def test_multiple_turns(self, engine, mock_llm):
        engine.start_session(topic="hobbies")
        mock_llm.chat.return_value = "Response 1"
        engine.send_message("Turn 1")
        mock_llm.chat.return_value = "Response 2"
        engine.send_message("Turn 2")
        result = engine.send_message("Turn 3")
        assert result["turn_count"] == 3

    def test_send_message_without_session_raises(self, db, mock_llm):
        engine = ConversationEngine(db=db, llm=mock_llm)
        with pytest.raises(RuntimeError, match="Session not started"):
            engine.send_message("Hello")


class TestConversationEngineEnd:
    def test_end_session_saves_transcript(self, engine, mock_llm, db):
        from tests._evidence import LONG_SPEECH
        engine.start_session(topic="daily life")
        mock_llm.chat.return_value = "Nice!"
        for _ in range(4):
            engine.send_message(LONG_SPEECH)
        result = engine.end_session()
        assert result["session_id"] is not None
        assert result["turn_count"] == 4
        assert len(result["transcript"]) == 9  # opening + four user/response pairs


class TestDifficultyLevels:
    def test_all_levels_exist(self):
        for level in range(1, 6):
            assert level in DIFFICULTY_LEVELS
            assert "description" in DIFFICULTY_LEVELS[level]
            assert "instructions" in DIFFICULTY_LEVELS[level]

    def test_difficulty_in_system_prompt(self, engine):
        engine.start_session(topic="test", difficulty=5)
        assert "Challenging" in engine._context.system_prompt


class TestTopics:
    def test_topics_exist(self):
        assert len(TOPICS) > 0
        for category, topics in TOPICS.items():
            assert len(topics) > 0
