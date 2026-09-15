"""Owner-scoped profile, onboarding, and learning-summary routes."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.owner_persistence import (
    MAX_PRACTICE_MINUTES,
    OwnerPersistence,
    OwnerPersistenceError,
    get_owner_persistence,
)

router = APIRouter(prefix="/api/profile", tags=["profile"])


class OnboardingRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    career_goal: str = Field(default="", max_length=300)
    target_role: str = Field(default="", max_length=200)
    current_english_level: str = Field(default="intermediate", max_length=40)
    main_goals: list[str] = Field(default_factory=list, max_length=10)
    preferred_practice_duration: int = Field(default=15, ge=1, le=MAX_PRACTICE_MINUTES)


class ProfileUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, max_length=120)
    education: Optional[str] = Field(default=None, max_length=300)
    career_goal: Optional[str] = Field(default=None, max_length=300)
    target_role: Optional[str] = Field(default=None, max_length=200)
    current_english_level: Optional[str] = Field(default=None, max_length=40)
    main_goals: Optional[list[str]] = Field(default=None, max_length=10)
    interests: Optional[list[str]] = Field(default=None, max_length=20)
    preferred_practice_duration: Optional[int] = Field(default=None, ge=1, le=MAX_PRACTICE_MINUTES)


@router.post("/onboarding")
def complete_onboarding(
    request: OnboardingRequest,
    persistence: OwnerPersistence = Depends(get_owner_persistence),
):
    """Save the caller's own onboarding answers so coaching starts personalized."""
    try:
        persistence.update_profile({**request.model_dump(), "onboarding_completed": True})
    except OwnerPersistenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"status": "ok", "message": f"Welcome, {request.name.strip()}! Your coach is ready."}


@router.get("")
def get_profile(persistence: OwnerPersistence = Depends(get_owner_persistence)):
    """Return only the calling owner's profile."""
    values = persistence.get_profile().values
    return {
        "name": values.get("name") or "",
        "education": values.get("education") or "",
        "career_goal": values.get("career_goal") or "",
        "target_role": values.get("target_role") or "",
        "current_english_level": values.get("current_english_level") or "intermediate",
        "main_goals": values.get("main_goals") or [],
        "interview_goals": values.get("interview_goals") or [],
        "public_speaking_goals": values.get("public_speaking_goals") or [],
        "strengths": values.get("strengths") or [],
        "weaknesses": values.get("weaknesses") or [],
        "common_grammar_mistakes": values.get("common_grammar_mistakes") or [],
        "frequent_filler_words": values.get("frequent_filler_words") or [],
        "interests": values.get("interests") or [],
        "preferred_practice_duration": values.get("preferred_practice_duration") or 15,
        "onboarding_completed": bool(values.get("onboarding_completed")),
    }


@router.patch("")
def update_profile(
    request: ProfileUpdateRequest,
    persistence: OwnerPersistence = Depends(get_owner_persistence),
):
    """Update only the calling owner's profile fields."""
    try:
        updated = persistence.update_profile(request.model_dump(exclude_none=True))
    except OwnerPersistenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not updated:
        return {"status": "no_changes"}
    return {"status": "ok", "updated_fields": sorted(updated)}


@router.get("/learning")
def get_learning_summary(persistence: OwnerPersistence = Depends(get_owner_persistence)):
    """Summarize what the coach has learned about this owner only."""
    values = persistence.get_profile().values
    return {
        "profile": {
            "name": values.get("name") or "",
            "level": values.get("current_english_level") or "intermediate",
            "weaknesses": values.get("weaknesses") or [],
            "strengths": values.get("strengths") or [],
            "filler_words": values.get("frequent_filler_words") or [],
        },
        "observations": persistence.learning_observations(limit=10),
        "recurring_mistakes": [
            {
                "text": mistake["text"],
                "correction": mistake["correction"],
                "frequency": mistake["frequency"],
            }
            for mistake in persistence.recurring_mistakes(min_frequency=2, limit=5)
        ],
        "skill_scores": persistence.latest_skill_scores(),
    }
