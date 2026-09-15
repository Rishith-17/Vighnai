"""
Tests for database models and repository CRUD operations.
Uses an in-memory SQLite database for isolation.
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import (
    UserProfile,
    Session,
    SessionSummary,
    SkillScore,
    Mistake,
    Vocabulary,
    CoachingMemory,
)
from app.repositories import (
    ProfileRepository,
    SessionRepository,
    SummaryRepository,
    SkillScoreRepository,
    MistakeRepository,
    VocabularyRepository,
    CoachingMemoryRepository,
)


@pytest.fixture
def db():
    """Create an in-memory database for testing."""
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    TestSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = TestSession()
    try:
        yield session
    finally:
        session.close()


# ── Profile Tests ──


class TestProfileRepository:
    def test_ensure_exists_creates_profile(self, db):
        profile = ProfileRepository.ensure_exists(db)
        assert profile is not None
        assert profile.id == 1
        assert profile.current_english_level == "intermediate"

    def test_get_returns_profile(self, db):
        ProfileRepository.ensure_exists(db)
        profile = ProfileRepository.get(db)
        assert profile is not None
        assert profile.id == 1

    def test_update_merges_fields(self, db):
        ProfileRepository.ensure_exists(db)
        ProfileRepository.update(db, name="Rishi", career_goal="Software Engineer")
        profile = ProfileRepository.get(db)
        assert profile.name == "Rishi"
        assert profile.career_goal == "Software Engineer"
        # Other fields should remain unchanged
        assert profile.current_english_level == "intermediate"

    def test_update_does_not_overwrite_with_none(self, db):
        ProfileRepository.ensure_exists(db)
        ProfileRepository.update(db, name="Rishi")
        ProfileRepository.update(db, career_goal="SDE", name=None)
        profile = ProfileRepository.get(db)
        assert profile.name == "Rishi"  # Not overwritten
        assert profile.career_goal == "SDE"

    def test_create_with_kwargs(self, db):
        profile = ProfileRepository.create(
            db,
            name="Test User",
            current_english_level="beginner",
            preferred_practice_duration=10,
        )
        assert profile.name == "Test User"
        assert profile.current_english_level == "beginner"
        assert profile.preferred_practice_duration == 10


# ── Session Tests ──


class TestSessionRepository:
    def test_create_session(self, db):
        session = SessionRepository.create(db, session_type="conversation", topic="Daily life")
        assert session.id is not None
        assert session.session_type == "conversation"
        assert session.topic == "Daily life"
        assert session.status == "active"

    def test_complete_session(self, db):
        session = SessionRepository.create(db, session_type="interview")
        from tests._evidence import LONG_SPEECH
        transcript = [
            {"role": "ai", "text": "Tell me about yourself."},
            {"role": "user", "text": LONG_SPEECH},
        ]
        completed = SessionRepository.complete(db, session.id, transcript)
        assert completed.status == "completed"
        assert completed.end_time is not None
        assert completed.transcript == transcript
        assert completed.duration_seconds >= 0

    def test_get_recent(self, db):
        SessionRepository.create(db, session_type="conversation", topic="Tech")
        SessionRepository.create(db, session_type="interview", topic="Behavioral")
        SessionRepository.create(db, session_type="confidence", topic="Presentation")
        recent = SessionRepository.get_recent(db, limit=2)
        assert len(recent) == 2

    def test_get_by_type(self, db):
        SessionRepository.create(db, session_type="conversation")
        SessionRepository.create(db, session_type="interview")
        SessionRepository.create(db, session_type="conversation")
        conversations = SessionRepository.get_by_type(db, "conversation")
        assert len(conversations) == 2

    def test_update_transcript(self, db):
        session = SessionRepository.create(db, session_type="conversation")
        transcript = [{"role": "user", "text": "Hello"}]
        updated = SessionRepository.update_transcript(db, session.id, transcript)
        assert updated.transcript == transcript


# ── Summary Tests ──


class TestSummaryRepository:
    def test_create_summary(self, db):
        session = SessionRepository.create(db, session_type="conversation")
        summary = SummaryRepository.create(
            db,
            session_id=session.id,
            important_mistakes=[{"original": "good in", "correction": "good at"}],
            overall_score=7.5,
            strongest_area="vocabulary",
            biggest_weakness="grammar",
        )
        assert summary.session_id == session.id
        assert summary.overall_score == 7.5
        assert len(summary.important_mistakes) == 1

    def test_get_by_session(self, db):
        session = SessionRepository.create(db, session_type="interview")
        SummaryRepository.create(db, session_id=session.id, overall_score=8.0)
        summary = SummaryRepository.get_by_session(db, session.id)
        assert summary is not None
        assert summary.overall_score == 8.0


# ── Skill Score Tests ──


class TestSkillScoreRepository:
    def test_record_score(self, db):
        score = SkillScoreRepository.record(db, "grammar", "english", 7.0)
        assert score.skill_name == "grammar"
        assert score.category == "english"
        assert score.score == 7.0

    def test_get_latest(self, db):
        SkillScoreRepository.record(db, "grammar", "english", 5.0)
        SkillScoreRepository.record(db, "grammar", "english", 7.0)
        latest = SkillScoreRepository.get_latest(db, "grammar")
        assert latest.score == 7.0

    def test_get_history(self, db):
        for i in range(5):
            SkillScoreRepository.record(db, "fluency", "english", float(i + 5))
        history = SkillScoreRepository.get_history(db, "fluency", limit=3)
        assert len(history) == 3


# ── Mistake Tests ──


class TestMistakeRepository:
    def test_add_new_mistake(self, db):
        mistake = MistakeRepository.add_or_increment(
            db,
            original_text="good in programming",
            correction="good at programming",
            explanation="Use 'good at' for skills",
            category="grammar",
        )
        assert mistake.frequency == 1
        assert mistake.resolved is False

    def test_increment_existing_mistake(self, db):
        MistakeRepository.add_or_increment(
            db, original_text="I am agree", correction="I agree"
        )
        mistake = MistakeRepository.add_or_increment(
            db, original_text="I am agree", correction="I agree"
        )
        assert mistake.frequency == 2

    def test_get_recurring(self, db):
        MistakeRepository.add_or_increment(db, "error1", "fix1")
        m = MistakeRepository.add_or_increment(db, "error2", "fix2")
        MistakeRepository.add_or_increment(db, "error2", "fix2")  # frequency=2
        recurring = MistakeRepository.get_recurring(db, min_frequency=2)
        assert len(recurring) == 1
        assert recurring[0].original_text == "error2"

    def test_resolve_mistake(self, db):
        mistake = MistakeRepository.add_or_increment(db, "err", "fix")
        resolved = MistakeRepository.resolve(db, mistake.id)
        assert resolved.resolved is True
        assert resolved.resolved_at is not None


# ── Vocabulary Tests ──


class TestVocabularyRepository:
    def test_add_new_word(self, db):
        vocab = VocabularyRepository.add(db, "eloquent", context="He gave an eloquent speech")
        assert vocab.word == "eloquent"
        assert vocab.mastery_level == 1

    def test_add_existing_word_updates(self, db):
        VocabularyRepository.add(db, "resilient", context="context1")
        vocab = VocabularyRepository.add(db, "resilient", context="context2")
        assert vocab.context == "context2"

    def test_get_learning(self, db):
        VocabularyRepository.add(db, "word1")
        VocabularyRepository.add(db, "word2")
        learning = VocabularyRepository.get_learning(db)
        assert len(learning) == 2

    def test_update_mastery(self, db):
        vocab = VocabularyRepository.add(db, "ephemeral")
        updated = VocabularyRepository.update_mastery(db, vocab.id, 3)
        assert updated.mastery_level == 3


# ── Coaching Memory Tests ──


class TestCoachingMemoryRepository:
    def test_set_new_memory(self, db):
        mem = CoachingMemoryRepository.set(
            db,
            key="prefers_formal_english",
            value="User tends to use formal language",
            category="preference",
        )
        assert mem.key == "prefers_formal_english"
        assert mem.confidence == 0.5

    def test_set_updates_existing(self, db):
        CoachingMemoryRepository.set(db, key="filler_habit", value="uses 'basically' often")
        mem = CoachingMemoryRepository.set(
            db, key="filler_habit", value="uses 'basically' and 'actually' often", confidence=0.8
        )
        assert "actually" in mem.value
        assert mem.confidence == 0.8

    def test_get_by_category(self, db):
        CoachingMemoryRepository.set(db, "obs1", "val1", category="observation")
        CoachingMemoryRepository.set(db, "pref1", "val2", category="preference")
        observations = CoachingMemoryRepository.get_by_category(db, "observation")
        assert len(observations) == 1
        assert observations[0].key == "obs1"

    def test_get_all(self, db):
        CoachingMemoryRepository.set(db, "k1", "v1")
        CoachingMemoryRepository.set(db, "k2", "v2")
        all_mem = CoachingMemoryRepository.get_all(db)
        assert len(all_mem) == 2
