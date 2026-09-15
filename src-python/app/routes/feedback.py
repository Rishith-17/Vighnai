"""Owner-scoped coaching feedback routes.

Analysis reads only the caller's own completed session, and any recurring
mistake it records lands in that caller's own partition. A session belonging to
another owner is indistinguishable from one that does not exist.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException

from app.dialogue_persistence import (
    DIALOGUE_MODES,
    DialoguePersistenceError,
    SQLDialoguePersistence,
    dialogue_persistence_factory,
)
from app.engines.analyzer import SessionAnalyzer
from app.owner_persistence import OwnerPersistence, get_owner_persistence

router = APIRouter(prefix="/api/feedback", tags=["feedback"])

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
# Coaching analysis applies to the free-form dialogue formats. Scored modes own
# their own strict reports and must not be re-analyzed through this route.
ANALYZABLE_MODES = ("conversation", "confidence")


def _valid_session_id(value: str) -> str:
    candidate = str(value or "").strip()
    if not _SAFE_ID.fullmatch(candidate):
        raise HTTPException(status_code=404, detail="Session not found")
    return candidate


def _load_owned(factory, session_id: str):
    """Resolve the caller's own analyzable session, or report it as missing."""
    for mode in ANALYZABLE_MODES:
        persistence = factory(mode)
        try:
            snapshot = persistence.load(session_id)
        except DialoguePersistenceError:
            continue
        return persistence, snapshot, mode
    raise HTTPException(status_code=404, detail="Session not found")


@router.post("/{session_id}/analyze")
def analyze_session(
    session_id: str,
    factory=Depends(dialogue_persistence_factory),
    owner: OwnerPersistence = Depends(get_owner_persistence),
):
    """Analyze one of the caller's completed sessions and store the result."""
    sid = _valid_session_id(session_id)
    persistence, snapshot, mode = _load_owned(factory, sid)
    if snapshot.status != "completed":
        raise HTTPException(
            status_code=422,
            detail="Only completed sessions with validated participant evidence can be analyzed.",
        )

    from app.repositories import has_meaningful_participant_evidence

    if not has_meaningful_participant_evidence(snapshot.transcript):
        raise HTTPException(
            status_code=422,
            detail="No meaningful participant evidence was recorded for this session.",
        )

    is_sql = isinstance(persistence, SQLDialoguePersistence)
    english_level = str(owner.get_profile().values.get("current_english_level") or "intermediate")
    feedback = SessionAnalyzer(persistence.scorer_db if is_sql else None).analyze(
        session_id=sid,
        transcript=snapshot.transcript,
        session_type=mode,
        english_level=english_level,
        # In owner-scoped mode this route owns persistence, so the engine
        # performs pure analysis with no global side effects.
        persist=is_sql,
    )
    payload = {
        "session_id": sid,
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
    if not is_sql:
        persistence.save_feedback(sid, payload)
        for mistake in feedback.important_mistakes[:10]:
            original = str(mistake.get("original") or "").strip()
            if not original:
                continue
            owner.record_mistake(
                signature=original,
                values={
                    "original_text": original[:500],
                    "correction": str(mistake.get("correction") or "")[:500],
                    "explanation": str(mistake.get("explanation") or "")[:500],
                    "category": "grammar",
                },
            )
    return payload


@router.get("/{session_id}")
def get_feedback(session_id: str, factory=Depends(dialogue_persistence_factory)):
    """Return previously stored feedback for one of the caller's own sessions."""
    sid = _valid_session_id(session_id)
    persistence, _snapshot, _mode = _load_owned(factory, sid)
    stored = persistence.get_feedback(sid)
    if not stored:
        raise HTTPException(status_code=404, detail="No feedback found for this session")
    return stored
