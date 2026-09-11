"""
Tests for Personal Memory & Profile Learning Engine.
"""

import json
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.repositories import (
    ProfileRepository,
    MistakeRepository,
    CoachingMemoryRepository,
)
from app.engines.analyzer import SessionFeedback
from app.engines.memory import MemoryManager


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


MOCK_MEMORY_RESPONSE = json.dumps({
    "profile_updates": {
        "current_english_level": None,
        "new_weaknesses": ["preposition usage"],
        "resolved_weaknesses": [],
        "new_filler_words": ["basically"],
        "new_interests": ["machine learning"],
    },
    "coaching_observations": [
        {"key": "hesitates_on_prepositions", "value": "User consistently struggles with in/at/on prepositions", "category": "observation"},
        {"key": "improving_vocabulary", "value": "Vocabulary range is expanding session over session", "category": "observation"},
    ],
    "should_increase_difficulty": False,
    "should_decrease_difficulty": False,
    "reasoning": "User shows consistent preposition issues but vocabulary is improving.",
})


@pytest.fixture
def mock_llm():
    llm = MagicMock()
    llm.single_prompt.return_value = MOCK_MEMORY_RESPONSE
    return llm


@pytest.fixture
def sample_feedback():
    return SessionFeedback(
        session_id=1,
        important_mistakes=[
            {"original": "good in programming", "correction": "good at programming", "explanation": "Use at for skills"},
        ],
        filler_words=["basically", "actually"],
        repeated_mistakes=["preposition errors"],
        confidence_observations=["Hesitates before complex sentences"],
        what_improved=["Vocabulary range", "Sentence structure"],
        what_needs_work=["Preposition usage", "Filler word reduction"],
        strongest_area="vocabulary",
        biggest_weakness="grammar",
        overall_score=6.5,
        skill_scores={"grammar": 5.5, "vocabulary": 7.5},
        recommended_next_practice="Focus on prepositions",
    )


@pytest.fixture
def manager(db, mock_llm):
    ProfileRepository.create(
        db,
        name="Rishi",
        current_english_level="intermediate",
        interests=["technology"],
        weaknesses=["article usage"],
        frequent_filler_words=["actually"],
    )
    return MemoryManager(db=db, llm=mock_llm)


class TestProcessSessionFeedback:
    def test_updates_profile_with_new_weaknesses(self, manager, sample_feedback, db):
        manager.process_session_feedback(sample_feedback)
        profile = ProfileRepository.get(db)
        assert "preposition usage" in profile.weaknesses

    def test_adds_new_filler_words(self, manager, sample_feedback, db):
        manager.process_session_feedback(sample_feedback)
        profile = ProfileRepository.get(db)
        assert "basically" in profile.frequent_filler_words

    def test_adds_new_interests(self, manager, sample_feedback, db):
        manager.process_session_feedback(sample_feedback)
        profile = ProfileRepository.get(db)
        assert "machine learning" in profile.interests
        assert "technology" in profile.interests  # Original preserved

    def test_saves_coaching_observations(self, manager, sample_feedback, db):
        manager.process_session_feedback(sample_feedback)
        obs = CoachingMemoryRepository.get(db, "hesitates_on_prepositions")
        assert obs is not None
        assert "prepositions" in obs.value

    def test_returns_updates_summary(self, manager, sample_feedback):
        result = manager.process_session_feedback(sample_feedback)
        assert "updates_made" in result
        assert len(result["updates_made"]) > 0
        assert "reasoning" in result

    def test_difficulty_recommendations(self, manager, sample_feedback):
        result = manager.process_session_feedback(sample_feedback)
        assert "should_increase_difficulty" in result
        assert "should_decrease_difficulty" in result


class TestLevelUpdate:
    def test_updates_english_level_when_changed(self, db, sample_feedback):
        ProfileRepository.create(db, name="Test", current_english_level="beginner")
        llm = MagicMock()
        llm.single_prompt.return_value = json.dumps({
            "profile_updates": {"current_english_level": "intermediate", "new_weaknesses": [], "resolved_weaknesses": [], "new_filler_words": [], "new_interests": []},
            "coaching_observations": [],
            "should_increase_difficulty": True,
            "should_decrease_difficulty": False,
            "reasoning": "User is clearly at intermediate level now.",
        })
        mgr = MemoryManager(db=db, llm=llm)
        mgr.process_session_feedback(sample_feedback)
        profile = ProfileRepository.get(db)
        assert profile.current_english_level == "intermediate"


class TestRecurringMistakes:
    def test_updates_profile_with_recurring(self, db, mock_llm):
        ProfileRepository.create(db, name="Test", weaknesses=[])
        # Add same mistake 3 times
        for _ in range(3):
            MistakeRepository.add_or_increment(db, "good in", "good at", category="grammar")

        mgr = MemoryManager(db=db, llm=mock_llm)
        updates = mgr.update_from_recurring_mistakes()
        assert len(updates) > 0

        profile = ProfileRepository.get(db)
        assert any("good in" in w for w in profile.weaknesses)


class TestResolveImprovements:
    def test_resolves_fixed_mistakes(self, db):
        ProfileRepository.create(db, name="Test")
        m = MistakeRepository.add_or_increment(db, "good in programming", "good at programming")

        llm = MagicMock()
        llm.single_prompt.return_value = json.dumps({
            "profile_updates": {"current_english_level": None, "new_weaknesses": [], "resolved_weaknesses": ["good in"], "new_filler_words": [], "new_interests": []},
            "coaching_observations": [],
            "should_increase_difficulty": False,
            "should_decrease_difficulty": False,
            "reasoning": "User has fixed the preposition issue.",
        })

        feedback = SessionFeedback(session_id=1, what_improved=["preposition usage"])
        mgr = MemoryManager(db=db, llm=llm)
        mgr.process_session_feedback(feedback)

        from app.models import Mistake
        resolved = db.query(Mistake).filter(Mistake.id == m.id).first()
        assert resolved.resolved is True


class TestLearningSummary:
    def test_returns_structured_summary(self, manager, db):
        CoachingMemoryRepository.set(db, "test_obs", "test value", category="observation")
        summary = manager.get_learning_summary()
        assert "profile" in summary
        assert "observations" in summary
        assert "recurring_mistakes" in summary
        assert "skill_scores" in summary
        assert summary["profile"]["name"] == "Rishi"
