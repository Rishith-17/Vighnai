"""
Progress API routes.
Provides skill trends, session history, and improvement tracking.
"""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session as DBSession

from app.database import get_db
from app.repositories import (
    SkillScoreRepository,
    SessionRepository,
    MistakeRepository,
    SummaryRepository,
    StrictReportRepository,
)

router = APIRouter(prefix="/api/progress", tags=["progress"])


@router.get("")
def get_progress(db: DBSession = Depends(get_db)):
    """
    Get overall progress data:
    - Skill score trends (last 10 data points per skill)
    - Recent improvements
    - Recurring weaknesses
    - Session count by type
    """
    # Skill trends — include core conversation skills AND the new mode
    # per-category + overall skills so presentation/interview/fundamentals chart.
    skill_names = [
        # Core (conversation/interview/confidence)
        "grammar", "vocabulary", "fluency", "clarity", "confidence",
        "pronunciation", "pace",
        # Per-mode overall scores (0-10 scale, from strict reports)
        "presentation_overall", "resume_interview_overall", "fundamentals_overall",
        # Presentation categories
        "structure", "delivery_confidence", "filler_control", "slide_coverage",
        "engagement", "qa_handling",
        # Interview categories
        "resume_relevance", "structure_star", "technical_depth",
        "communication", "professionalism",
    ]
    trends = {}
    for skill in skill_names:
        history = SkillScoreRepository.get_history(db, skill, limit=10)
        if not history:
            continue  # only include skills the user actually has data for
        trends[skill] = [
            {"score": h.score, "recorded_at": h.recorded_at.isoformat() if h.recorded_at else None}
            for h in reversed(history)  # oldest first for charting
        ]

    # Current scores (newest per skill)
    latest = SkillScoreRepository.get_all_latest(db)
    current_scores = {s.skill_name: s.score for s in latest}

    # Recurring weaknesses
    recurring = MistakeRepository.get_recurring(db, min_frequency=2, limit=5)
    weaknesses = [
        {
            "text": m.original_text,
            "correction": m.correction,
            "frequency": m.frequency,
            "category": m.category,
        }
        for m in recurring
    ]

    # Recent improvements (from summaries)
    recent_summaries = SummaryRepository.get_recent(db, limit=5)
    improvements = []
    for s in recent_summaries:
        if s.what_improved:
            for item in s.what_improved:
                if item not in improvements:
                    improvements.append(item)

    # Session counts — include all mode types.
    all_sessions = SessionRepository.get_recent(db, limit=200)
    session_counts = {
        "conversation": 0, "interview": 0, "confidence": 0,
        "presentation": 0, "resume_interview": 0, "fundamentals": 0,
        "total": 0,
    }
    for s in all_sessions:
        if s.status == "completed":
            session_counts["total"] += 1
            if s.session_type in session_counts:
                session_counts[s.session_type] += 1

    # Recent strict reports (presentation / resume_interview / fundamentals) so
    # the frontend can surface the 0-100 scored sessions over time.
    recent_reports = StrictReportRepository.get_recent(db, limit=10)
    strict_reports = [
        {
            "session_id": r.session_id,
            "mode": r.mode,
            "overall_score": r.overall_score,
            "category_scores": r.category_scores,
            "top_actions": r.top_actions,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in recent_reports
    ]

    return {
        "trends": trends,
        "current_scores": current_scores,
        "recurring_weaknesses": weaknesses,
        "recent_improvements": improvements[:5],
        "session_counts": session_counts,
        "strict_reports": strict_reports,
    }


@router.get("/history")
def get_session_history(limit: int = 20, db: DBSession = Depends(get_db)):
    """Get session history with summaries."""
    sessions = SessionRepository.get_recent(db, limit=limit)

    history = []
    for s in sessions:
        summary = SummaryRepository.get_by_session(db, s.id)
        history.append({
            "id": s.id,
            "type": s.session_type,
            "topic": s.topic,
            "status": s.status,
            "duration_seconds": s.duration_seconds,
            "created_at": s.created_at.isoformat() if s.created_at else None,
            "score": summary.overall_score if summary else None,
            "strongest": summary.strongest_area if summary else None,
            "weakest": summary.biggest_weakness if summary else None,
        })

    return {"sessions": history}
