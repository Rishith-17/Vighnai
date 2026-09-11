"""
Feedback & Analysis API routes.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session as DBSession

from app.database import get_db
from app.repositories import SessionRepository, ProfileRepository, SummaryRepository
from app.engines.analyzer import SessionAnalyzer

router = APIRouter(prefix="/api/feedback", tags=["feedback"])


@router.post("/{session_id}/analyze")
def analyze_session(session_id: int, db: DBSession = Depends(get_db)):
    """
    Analyze a completed session and return structured feedback.
    Stores results in the database for future reference.
    """
    session = SessionRepository.get(db, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    if not session.transcript:
        raise HTTPException(status_code=400, detail="Session has no transcript")

    profile = ProfileRepository.ensure_exists(db)

    analyzer = SessionAnalyzer(db)
    feedback = analyzer.analyze(
        session_id=session_id,
        transcript=session.transcript,
        session_type=session.session_type,
        english_level=profile.current_english_level,
    )

    return {
        "session_id": session_id,
        "overall_score": feedback.overall_score,
        "strongest_area": feedback.strongest_area,
        "biggest_weakness": feedback.biggest_weakness,
        "important_mistakes": feedback.important_mistakes,
        "filler_words": feedback.filler_words,
        "what_improved": feedback.what_improved,
        "what_needs_work": feedback.what_needs_work,
        "skill_scores": feedback.skill_scores,
        "recommended_next_practice": feedback.recommended_next_practice,
    }


@router.get("/{session_id}")
def get_feedback(session_id: int, db: DBSession = Depends(get_db)):
    """Get previously stored feedback for a session."""
    summary = SummaryRepository.get_by_session(db, session_id)
    if not summary:
        raise HTTPException(status_code=404, detail="No feedback found for this session")

    return {
        "session_id": session_id,
        "overall_score": summary.overall_score,
        "strongest_area": summary.strongest_area,
        "biggest_weakness": summary.biggest_weakness,
        "important_mistakes": summary.important_mistakes,
        "what_improved": summary.what_improved,
        "what_needs_work": summary.what_needs_work,
        "recommended_next_practice": summary.recommended_next_practice,
    }
