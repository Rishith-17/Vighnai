"""Owner-scoped home screen and Coach Me routes."""

from fastapi import APIRouter, Depends

from app.engines.coach import CoachBrain, evidence_from_owner, evidence_from_sql
from app.owner_persistence import (
    OwnerPersistence,
    SQLOwnerPersistence,
    get_owner_persistence,
)

router = APIRouter(prefix="/api/home", tags=["home"])


def _coach(persistence: OwnerPersistence) -> CoachBrain:
    """Build the coach from whichever owner-scoped evidence source is active."""
    if isinstance(persistence, SQLOwnerPersistence):
        return CoachBrain(evidence_from_sql(persistence.db))
    return CoachBrain(evidence_from_owner(persistence))


@router.get("")
def get_home_data(persistence: OwnerPersistence = Depends(get_owner_persistence)):
    """Return this owner's greeting, scores, plan, and recent practice only."""
    profile = persistence.get_profile().values
    return {
        "profile": {
            "name": profile.get("name") or "there",
            "english_level": profile.get("current_english_level") or "intermediate",
            "onboarding_completed": bool(profile.get("onboarding_completed")),
        },
        "scores": persistence.latest_skill_scores(),
        "daily_plan": _coach(persistence).get_daily_plan(),
        "recent_sessions": persistence.recent_sessions(limit=3),
        "recurring_weaknesses": [
            {
                "text": mistake["text"],
                "frequency": mistake["frequency"],
                "category": mistake["category"],
            }
            for mistake in persistence.recurring_mistakes(min_frequency=2, limit=3)
        ],
    }


@router.get("/coach-me")
def coach_me(persistence: OwnerPersistence = Depends(get_owner_persistence)):
    """Recommend one next exercise from this owner's own practice history."""
    recommendation = _coach(persistence).recommend()
    return {
        "mode": recommendation.mode,
        "topic": recommendation.topic,
        "reason": recommendation.reason,
        "difficulty": recommendation.difficulty,
        "duration_minutes": recommendation.duration_minutes,
        "exercise_description": recommendation.exercise_description,
        "basis": recommendation.basis,
        "confidence": recommendation.confidence,
        "evidence": recommendation.evidence,
    }
