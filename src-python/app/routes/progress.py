"""Owner-scoped, evidence-aware progress routes."""

from fastapi import APIRouter, Depends, HTTPException, Query

from app.owner_persistence import (
    KNOWN_MODES,
    MAX_PROGRESS_REPORTS,
    OwnerPersistence,
    get_owner_persistence,
)

router = APIRouter(prefix="/api/progress", tags=["progress"])


@router.get("")
def get_progress(persistence: OwnerPersistence = Depends(get_owner_persistence)):
    """Return this owner's completed, mode-scoped assessment history.

    Scores from different modes use different rubrics, so this endpoint never
    blends same-named skills across rubrics into a false universal score.
    """
    return {
        # Retained as empty compatibility fields until a calibrated common
        # rubric exists; the UI deliberately renders per-mode evidence only.
        "trends": {},
        "current_scores": {},
        "mode_progress": persistence.mode_progress(),
        "recurring_weaknesses": persistence.recurring_mistakes(min_frequency=2, limit=5),
        "recent_improvements": [],
        "session_counts": persistence.completed_session_counts(),
        "strict_reports": persistence.recent_reports(limit=10),
    }


@router.get("/modes/{mode}")
def get_mode_progress_detail(
    mode: str,
    limit: int = Query(default=MAX_PROGRESS_REPORTS, ge=1, le=MAX_PROGRESS_REPORTS),
    persistence: OwnerPersistence = Depends(get_owner_persistence),
):
    """Return this owner's chronological score evidence for one practice rubric."""
    if mode not in KNOWN_MODES:
        raise HTTPException(status_code=404, detail="Unknown practice mode")
    reports = persistence.recent_reports(limit=limit, mode=mode)
    return {
        "mode": mode,
        "reports": [
            {
                "session_id": report["session_id"],
                "created_at": report["created_at"],
                "overall_score": report["overall_score"],
                "category_scores": report["category_scores"],
                "strengths": report["strengths"],
                "top_actions": report["top_actions"],
            }
            # Oldest-first so the UI can chart improvement over time.
            for report in reversed(reports)
        ],
    }


@router.get("/history")
def get_session_history(
    limit: int = Query(default=20, ge=1, le=20),
    persistence: OwnerPersistence = Depends(get_owner_persistence),
):
    """Return this owner's recent sessions with any applicable assessment score."""
    scores = {
        report["session_id"]: report["overall_score"]
        for report in persistence.recent_reports(limit=MAX_PROGRESS_REPORTS)
    }
    history = []
    for session in persistence.recent_sessions(limit=limit):
        score = scores.get(session["id"])
        history.append({
            **session,
            "score": score,
            "score_scale": "0-100" if score is not None else None,
        })
    return {"sessions": history}
