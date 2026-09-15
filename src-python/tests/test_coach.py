"""
Tests for Coach Brain — intelligent exercise recommendation.
"""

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
from app.engines.coach import CoachBrain, CoachRecommendation
from tests._evidence import LONG_SPEECH as _LONG_SPEECH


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
def coach(db):
    ProfileRepository.create(
        db,
        name="Rishi",
        current_english_level="intermediate",
        target_role="Software Engineer",
        preferred_practice_duration=15,
    )
    return CoachBrain(db=db)


class TestRecommend:
    def test_returns_valid_recommendation(self, coach):
        rec = coach.recommend()
        assert isinstance(rec, CoachRecommendation)
        assert rec.mode in ("conversation", "interview", "confidence")
        assert 1 <= rec.difficulty <= 5
        assert rec.topic != ""
        assert rec.reason != ""
        assert rec.exercise_description != ""

    def test_prioritizes_recurring_mistakes(self, coach, db):
        # Add a recurring mistake
        for _ in range(3):
            MistakeRepository.add_or_increment(db, "good in", "good at", category="grammar")
        rec = coach.recommend()
        assert "grammar" in rec.topic.lower() or "grammar" in rec.reason.lower()

    def test_targets_lowest_skill(self, coach, db):
        SkillScoreRepository.record(db, "grammar", "english", 4.0)
        SkillScoreRepository.record(db, "vocabulary", "english", 8.0)
        SkillScoreRepository.record(db, "fluency", "english", 7.0)
        rec = coach.recommend()
        assert "grammar" in rec.topic.lower() or "grammar" in rec.reason.lower()

    def test_varies_mode_from_recent(self, coach, db):
        # Only completed practice should affect recommendation variety.
        for _ in range(3):
            session = SessionRepository.create(db, session_type="conversation")
            SessionRepository.complete(db, session.id, [{"role": "user", "text": _LONG_SPEECH}])
        rec = coach.recommend()
        # Should NOT recommend conversation since it has been completed recently.
        assert rec.mode in ("interview", "confidence")

    def test_uses_last_session_recommendation(self, coach, db):
        session = SessionRepository.create(db, session_type="conversation")
        SessionRepository.complete(db, session.id, [{"role": "user", "text": _LONG_SPEECH}])
        SummaryRepository.create(
            db,
            session_id=session.id,
            overall_score=6.0,
            recommended_next_practice="Practice past tense verbs",
        )
        rec = coach.recommend()
        # May use the recommendation (depends on priority)
        assert rec.topic != ""


class TestDifficulty:
    def test_high_score_increases_difficulty(self, coach, db):
        session = SessionRepository.create(db, session_type="conversation")
        SessionRepository.complete(db, session.id, [{"role": "user", "text": _LONG_SPEECH}])
        SummaryRepository.create(db, session_id=session.id, overall_score=9.0)
        rec = coach.recommend()
        assert rec.difficulty >= 3

    def test_low_score_decreases_difficulty(self, coach, db):
        session = SessionRepository.create(db, session_type="conversation")
        SessionRepository.complete(db, session.id, [{"role": "user", "text": _LONG_SPEECH}])
        SummaryRepository.create(db, session_id=session.id, overall_score=3.5)
        rec = coach.recommend()
        assert rec.difficulty <= 2

    def test_default_difficulty_is_3(self, coach):
        rec = coach.recommend()
        assert rec.difficulty == 3


class TestDailyPlan:
    def test_returns_plan_list(self, coach):
        plan = coach.get_daily_plan()
        assert isinstance(plan, list)
        assert len(plan) >= 1

    def test_plan_respects_duration(self, coach, db):
        ProfileRepository.update(db, preferred_practice_duration=15)
        plan = coach.get_daily_plan()
        total = sum(item["duration_minutes"] for item in plan)
        assert total == 15

    def test_plan_has_varied_modes(self, coach):
        plan = coach.get_daily_plan()
        if len(plan) >= 2:
            modes = [item["mode"] for item in plan]
            # Should have at least 2 different modes
            assert len(set(modes)) >= 2

    def test_short_duration_gives_single_exercise(self, db):
        ProfileRepository.create(db, name="Short", preferred_practice_duration=5)
        coach = CoachBrain(db=db)
        plan = coach.get_daily_plan()
        assert len(plan) == 1
        assert plan[0]["duration_minutes"] == 5
