"""
Profile, Onboarding, and Settings API routes.
"""

from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session as DBSession

from app.database import get_db
from app.repositories import ProfileRepository
from app.engines.memory import MemoryManager

router = APIRouter(prefix="/api/profile", tags=["profile"])


# ── Onboarding ──


class OnboardingRequest(BaseModel):
    name: str
    career_goal: str = ""
    target_role: str = ""
    current_english_level: str = "intermediate"
    main_goals: list[str] = []
    preferred_practice_duration: int = 15


@router.post("/onboarding")
def complete_onboarding(request: OnboardingRequest, db: DBSession = Depends(get_db)):
    """
    Complete the initial onboarding wizard.
    Saves basic profile info so the coach can start personalized from day one.
    """
    ProfileRepository.update(
        db,
        name=request.name,
        career_goal=request.career_goal,
        target_role=request.target_role,
        current_english_level=request.current_english_level,
        main_goals=request.main_goals,
        preferred_practice_duration=request.preferred_practice_duration,
        onboarding_completed=True,
    )

    return {"status": "ok", "message": f"Welcome, {request.name}! Your coach is ready."}


# ── Profile View/Edit ──


@router.get("")
def get_profile(db: DBSession = Depends(get_db)):
    """Get the full user profile."""
    profile = ProfileRepository.ensure_exists(db)
    return {
        "name": profile.name,
        "education": profile.education,
        "career_goal": profile.career_goal,
        "target_role": profile.target_role,
        "current_english_level": profile.current_english_level,
        "main_goals": profile.main_goals,
        "interview_goals": profile.interview_goals,
        "public_speaking_goals": profile.public_speaking_goals,
        "strengths": profile.strengths,
        "weaknesses": profile.weaknesses,
        "common_grammar_mistakes": profile.common_grammar_mistakes,
        "frequent_filler_words": profile.frequent_filler_words,
        "interests": profile.interests,
        "preferred_practice_duration": profile.preferred_practice_duration,
        "onboarding_completed": profile.onboarding_completed,
    }


class ProfileUpdateRequest(BaseModel):
    name: Optional[str] = None
    education: Optional[str] = None
    career_goal: Optional[str] = None
    target_role: Optional[str] = None
    current_english_level: Optional[str] = None
    main_goals: Optional[list[str]] = None
    interests: Optional[list[str]] = None
    preferred_practice_duration: Optional[int] = None


@router.patch("")
def update_profile(request: ProfileUpdateRequest, db: DBSession = Depends(get_db)):
    """Update specific profile fields."""
    updates = {k: v for k, v in request.model_dump().items() if v is not None}
    if not updates:
        return {"status": "no_changes"}

    ProfileRepository.update(db, **updates)
    return {"status": "ok", "updated_fields": list(updates.keys())}


# ── Learning Summary ──


@router.get("/learning")
def get_learning_summary(db: DBSession = Depends(get_db)):
    """Get what the coach has learned about the user."""
    manager = MemoryManager(db)
    return manager.get_learning_summary()
