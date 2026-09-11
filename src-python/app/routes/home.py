"""
Home Screen & Coach Me API routes.
Provides the data for the home screen: greeting, scores, daily plan, coach recommendation.
"""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session as DBSession

from app.database import get_db
from app.repositories import (
    ProfileRepository,
    SessionRepository,
    SkillScoreRepository,
    MistakeRepository,
)
from app.engines.coach import CoachBrain

router = APIRouter(prefix="/api/home", tags=["home"])


@router.get("")
def get_home_data(db: DBSession = Depends(get_db)):
    """
    Get all data needed for the home screen:
    - Greeting with name
    - Current scores summary
    - Today's focus / daily plan
    - Recent sessions
    """
    profile = ProfileRepository.ensure_exists(db)
    recent_sessions = SessionRepository.get_recent(db, limit=3)
    latest_scores = SkillScoreRepository.get_all_latest(db)
    recurring_mistakes = MistakeRepository.get_recurring(db, min_frequency=2, limit=3)

    # Build scores summary
    scores = {s.skill_name: s.score for s in latest_scores}

    # Get daily plan
    coach = CoachBrain(db)
    daily_plan = coach.get_daily_plan()

    return {
        "profile": {
            "name": profile.name or "there",
            "english_level": profile.current_english_level,
            "onboarding_completed": profile.onboarding_completed,
        },
        "scores": scores,
        "daily_plan": daily_plan,
        "recent_sessions": [
            {
                "id": s.id,
                "type": s.session_type,
                "topic": s.topic,
                "duration_seconds": s.duration_seconds,
                "status": s.status,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
            for s in recent_sessions
        ],
        "recurring_weaknesses": [
            {"text": m.original_text, "frequency": m.frequency, "category": m.category}
            for m in recurring_mistakes
        ],
    }


@router.get("/coach-me")
def coach_me(db: DBSession = Depends(get_db)):
    """
    'Coach Me' button — get a personalized exercise recommendation.
    The coach decides what you should practice based on your history.
    """
    coach = CoachBrain(db)
    rec = coach.recommend()

    return {
        "mode": rec.mode,
        "topic": rec.topic,
        "reason": rec.reason,
        "difficulty": rec.difficulty,
        "duration_minutes": rec.duration_minutes,
        "exercise_description": rec.exercise_description,
    }
