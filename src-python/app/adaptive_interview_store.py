"""Transactional ownership, turn, and finalization primitives for Mulaqat."""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DBSession, sessionmaker

from app.models import (
    AdaptiveInterviewState,
    AdaptiveInterviewTurn,
    Session,
    SkillScore,
    StrictReport,
    UserProfile,
)

TURN_LEASE_SECONDS = 300
FINALIZATION_LEASE_SECONDS = 300
CLAIM_WAIT_SECONDS = 30.0
CLAIM_POLL_SECONDS = 0.03


class AdaptiveOperationConflict(ValueError):
    """A durable interview operation conflicts with lifecycle or ownership state."""


def hash_access_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_access_token(db: DBSession, session_id: int, token: str) -> bool:
    state = db.query(AdaptiveInterviewState).filter(
        AdaptiveInterviewState.session_id == session_id
    ).first()
    if not state or not state.access_token_hash or not token:
        return False
    return hmac.compare_digest(state.access_token_hash, hash_access_token(token))


def _renew_operation_lease(
    db: DBSession,
    session_id: int,
    claim_token: str,
    operation_kind: str,
    client_turn_id: Optional[str] = None,
) -> bool:
    now = datetime.utcnow()
    lease_seconds = TURN_LEASE_SECONDS if operation_kind == "turn" else FINALIZATION_LEASE_SECONDS
    lease = now + timedelta(seconds=lease_seconds)
    try:
        updated = db.query(AdaptiveInterviewState).filter(
            AdaptiveInterviewState.session_id == session_id,
            AdaptiveInterviewState.operation_kind == operation_kind,
            AdaptiveInterviewState.operation_token == claim_token,
        ).update(
            {
                AdaptiveInterviewState.operation_expires_at: lease,
                AdaptiveInterviewState.updated_at: now,
            },
            synchronize_session=False,
        )
        if updated != 1:
            db.rollback()
            return False
        if operation_kind == "turn" and client_turn_id:
            db.query(AdaptiveInterviewTurn).filter(
                AdaptiveInterviewTurn.session_id == session_id,
                AdaptiveInterviewTurn.client_turn_id == client_turn_id,
                AdaptiveInterviewTurn.status == "processing",
                AdaptiveInterviewTurn.claim_token == claim_token,
            ).update(
                {
                    AdaptiveInterviewTurn.lease_expires_at: lease,
                    AdaptiveInterviewTurn.updated_at: now,
                },
                synchronize_session=False,
            )
        db.commit()
        return True
    except Exception:
        db.rollback()
        return False


@contextmanager
def operation_lease_heartbeat(
    db: DBSession,
    session_id: int,
    claim_token: str,
    operation_kind: str,
    client_turn_id: Optional[str] = None,
):
    """Renew an external-call lease from an independent database session."""
    if not _renew_operation_lease(
        db, session_id, claim_token, operation_kind, client_turn_id
    ):
        raise AdaptiveOperationConflict("Interview operation ownership was lost.")
    lease_seconds = TURN_LEASE_SECONDS if operation_kind == "turn" else FINALIZATION_LEASE_SECONDS
    interval = max(0.05, min(5.0, lease_seconds / 3.0))
    stop = threading.Event()
    SessionFactory = sessionmaker(bind=db.get_bind(), autocommit=False, autoflush=False)

    def heartbeat() -> None:
        while not stop.wait(interval):
            with SessionFactory() as heartbeat_db:
                if not _renew_operation_lease(
                    heartbeat_db,
                    session_id,
                    claim_token,
                    operation_kind,
                    client_turn_id,
                ):
                    return

    worker = threading.Thread(target=heartbeat, daemon=True, name="mulaqat-lease-heartbeat")
    worker.start()
    try:
        yield
    finally:
        stop.set()
        worker.join(timeout=max(1.0, interval * 2))


@dataclass(frozen=True)
class TurnClaim:
    replay_response: Optional[dict[str, Any]] = None
    claim_token: Optional[str] = None
    base_state_version: Optional[int] = None

    @property
    def is_replay(self) -> bool:
        return self.replay_response is not None


@dataclass(frozen=True)
class FinalizationClaim:
    replay_response: Optional[dict[str, Any]] = None
    claim_token: Optional[str] = None

    @property
    def is_replay(self) -> bool:
        return self.replay_response is not None


def get_completed_turn_replay(
    db: DBSession,
    session_id: int,
    client_turn_id: str,
    request_hash: str,
) -> Optional[dict[str, Any]]:
    """Return an exact completed replay before repeating external STT work."""
    session = db.query(Session).filter(Session.id == session_id).first()
    if not session or session.status != "active":
        raise AdaptiveOperationConflict("Interview is not active.")
    turn = db.query(AdaptiveInterviewTurn).filter(
        AdaptiveInterviewTurn.session_id == session_id,
        AdaptiveInterviewTurn.client_turn_id == client_turn_id,
    ).first()
    if not turn:
        return None
    if turn.request_hash != request_hash:
        raise AdaptiveOperationConflict(
            "client_turn_id was already used for a different candidate answer."
        )
    if turn.status == "completed" and turn.response is not None:
        return dict(turn.response)
    return None


def claim_turn(
    db: DBSession,
    session_id: int,
    client_turn_id: str,
    request_hash: str,
    *,
    wait_seconds: float = CLAIM_WAIT_SECONDS,
) -> TurnClaim:
    """Claim the sole per-session turn lease or replay a completed turn."""
    deadline = time.monotonic() + wait_seconds
    while True:
        db.rollback()
        db.expire_all()
        session = db.query(Session).filter(Session.id == session_id).first()
        state = db.query(AdaptiveInterviewState).filter(
            AdaptiveInterviewState.session_id == session_id
        ).first()
        if not session or not state:
            raise AdaptiveOperationConflict("Interview session not found.")
        if session.status != "active":
            raise AdaptiveOperationConflict("Interview is not active.")

        turn = db.query(AdaptiveInterviewTurn).filter(
            AdaptiveInterviewTurn.session_id == session_id,
            AdaptiveInterviewTurn.client_turn_id == client_turn_id,
        ).first()
        if turn is None:
            turn = AdaptiveInterviewTurn(
                session_id=session_id,
                client_turn_id=client_turn_id,
                request_hash=request_hash,
                status="pending",
            )
            db.add(turn)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
            continue
        if turn.request_hash != request_hash:
            raise AdaptiveOperationConflict(
                "client_turn_id was already used for a different candidate answer."
            )
        if turn.status == "completed" and turn.response is not None:
            return TurnClaim(replay_response=dict(turn.response))

        now = datetime.utcnow()
        lease_expired = turn.lease_expires_at is None or turn.lease_expires_at <= now
        can_claim_turn = turn.status != "processing" or lease_expired
        state_available = (
            state.operation_kind is None
            or state.operation_expires_at is None
            or state.operation_expires_at <= now
        )
        if can_claim_turn and state_available:
            claim_token = uuid.uuid4().hex
            lease = now + timedelta(seconds=TURN_LEASE_SECONDS)
            # Expire dead processing rows before activating a new row, preserving
            # the partial unique index that permits one processing turn/session.
            db.query(AdaptiveInterviewTurn).filter(
                AdaptiveInterviewTurn.session_id == session_id,
                AdaptiveInterviewTurn.status == "processing",
                AdaptiveInterviewTurn.lease_expires_at <= now,
            ).update(
                {
                    AdaptiveInterviewTurn.status: "stale",
                    AdaptiveInterviewTurn.claim_token: None,
                    AdaptiveInterviewTurn.updated_at: now,
                },
                synchronize_session=False,
            )
            claimed_state = db.query(AdaptiveInterviewState).filter(
                AdaptiveInterviewState.session_id == session_id,
                or_(
                    AdaptiveInterviewState.operation_kind.is_(None),
                    AdaptiveInterviewState.operation_expires_at.is_(None),
                    AdaptiveInterviewState.operation_expires_at <= now,
                ),
            ).update(
                {
                    AdaptiveInterviewState.operation_kind: "turn",
                    AdaptiveInterviewState.operation_token: claim_token,
                    AdaptiveInterviewState.operation_expires_at: lease,
                    AdaptiveInterviewState.updated_at: now,
                },
                synchronize_session=False,
            )
            if claimed_state == 1:
                claimed_turn = db.query(AdaptiveInterviewTurn).filter(
                    AdaptiveInterviewTurn.id == turn.id,
                    AdaptiveInterviewTurn.status != "completed",
                ).update(
                    {
                        AdaptiveInterviewTurn.status: "processing",
                        AdaptiveInterviewTurn.claim_token: claim_token,
                        AdaptiveInterviewTurn.base_state_version: int(state.state_version or 0),
                        AdaptiveInterviewTurn.lease_expires_at: lease,
                        AdaptiveInterviewTurn.attempt_count: int(turn.attempt_count or 0) + 1,
                        AdaptiveInterviewTurn.updated_at: now,
                    },
                    synchronize_session=False,
                )
                if claimed_turn == 1:
                    try:
                        db.commit()
                        return TurnClaim(
                            claim_token=claim_token,
                            base_state_version=int(state.state_version or 0),
                        )
                    except IntegrityError:
                        db.rollback()
                else:
                    db.rollback()
            else:
                db.rollback()

        if time.monotonic() >= deadline:
            raise AdaptiveOperationConflict("Another interview operation is still processing; retry shortly.")
        time.sleep(CLAIM_POLL_SECONDS)


def complete_turn(
    db: DBSession,
    *,
    session_id: int,
    client_turn_id: str,
    claim_token: str,
    base_state_version: int,
    orchestrator_state: dict,
    evidence: dict,
    usage: dict,
    metrics: dict,
    transcript: list,
    response: dict,
) -> None:
    """Commit a turn snapshot, canonical transcript, and replay response atomically."""
    now = datetime.utcnow()
    try:
        updated_state = db.query(AdaptiveInterviewState).filter(
            AdaptiveInterviewState.session_id == session_id,
            AdaptiveInterviewState.state_version == base_state_version,
            AdaptiveInterviewState.operation_kind == "turn",
            AdaptiveInterviewState.operation_token == claim_token,
        ).update(
            {
                AdaptiveInterviewState.orchestrator_state: orchestrator_state,
                AdaptiveInterviewState.evidence: evidence,
                AdaptiveInterviewState.usage: usage,
                AdaptiveInterviewState.metrics: metrics,
                AdaptiveInterviewState.transcript: transcript,
                AdaptiveInterviewState.state_version: AdaptiveInterviewState.state_version + 1,
                AdaptiveInterviewState.operation_kind: None,
                AdaptiveInterviewState.operation_token: None,
                AdaptiveInterviewState.operation_expires_at: None,
                AdaptiveInterviewState.updated_at: now,
            },
            synchronize_session=False,
        )
        updated_session = db.query(Session).filter(
            Session.id == session_id,
            Session.status == "active",
        ).update({Session.transcript: transcript}, synchronize_session=False)
        updated_turn = db.query(AdaptiveInterviewTurn).filter(
            AdaptiveInterviewTurn.session_id == session_id,
            AdaptiveInterviewTurn.client_turn_id == client_turn_id,
            AdaptiveInterviewTurn.status == "processing",
            AdaptiveInterviewTurn.claim_token == claim_token,
        ).update(
            {
                AdaptiveInterviewTurn.status: "completed",
                AdaptiveInterviewTurn.response: response,
                AdaptiveInterviewTurn.claim_token: None,
                AdaptiveInterviewTurn.lease_expires_at: None,
                AdaptiveInterviewTurn.updated_at: now,
            },
            synchronize_session=False,
        )
        if updated_state != 1 or updated_session != 1 or updated_turn != 1:
            raise AdaptiveOperationConflict("Interview state changed while this turn was processing.")
        db.commit()
    except Exception:
        db.rollback()
        raise


def release_turn(db: DBSession, session_id: int, client_turn_id: str, claim_token: str) -> None:
    """Release a failed turn claim without discarding its retry key."""
    now = datetime.utcnow()
    try:
        db.query(AdaptiveInterviewState).filter(
            AdaptiveInterviewState.session_id == session_id,
            AdaptiveInterviewState.operation_kind == "turn",
            AdaptiveInterviewState.operation_token == claim_token,
        ).update(
            {
                AdaptiveInterviewState.operation_kind: None,
                AdaptiveInterviewState.operation_token: None,
                AdaptiveInterviewState.operation_expires_at: None,
                AdaptiveInterviewState.updated_at: now,
            },
            synchronize_session=False,
        )
        db.query(AdaptiveInterviewTurn).filter(
            AdaptiveInterviewTurn.session_id == session_id,
            AdaptiveInterviewTurn.client_turn_id == client_turn_id,
            AdaptiveInterviewTurn.claim_token == claim_token,
        ).update(
            {
                AdaptiveInterviewTurn.status: "pending",
                AdaptiveInterviewTurn.claim_token: None,
                AdaptiveInterviewTurn.lease_expires_at: None,
                AdaptiveInterviewTurn.updated_at: now,
            },
            synchronize_session=False,
        )
        db.commit()
    except Exception:
        db.rollback()


def claim_finalization(
    db: DBSession, session_id: int, *, wait_seconds: float = CLAIM_WAIT_SECONDS
) -> FinalizationClaim:
    """Claim one durable scoring owner, or replay the completed final report."""
    deadline = time.monotonic() + wait_seconds
    while True:
        db.rollback()
        db.expire_all()
        session = db.query(Session).filter(Session.id == session_id).first()
        state = db.query(AdaptiveInterviewState).filter(
            AdaptiveInterviewState.session_id == session_id
        ).first()
        if not session or not state:
            raise AdaptiveOperationConflict("Interview session not found.")
        if session.status == "abandoned":
            raise AdaptiveOperationConflict("An abandoned interview cannot be completed.")
        if session.status == "completed" and state.final_report:
            return FinalizationClaim(replay_response=dict(state.final_report))

        now = datetime.utcnow()
        state_available = (
            state.operation_kind is None
            or state.operation_expires_at is None
            or state.operation_expires_at <= now
        )
        if state_available:
            claim_token = uuid.uuid4().hex
            lease = now + timedelta(seconds=FINALIZATION_LEASE_SECONDS)
            claimed = db.query(AdaptiveInterviewState).filter(
                AdaptiveInterviewState.session_id == session_id,
                or_(
                    AdaptiveInterviewState.operation_kind.is_(None),
                    AdaptiveInterviewState.operation_expires_at.is_(None),
                    AdaptiveInterviewState.operation_expires_at <= now,
                ),
            ).update(
                {
                    AdaptiveInterviewState.operation_kind: "finalize",
                    AdaptiveInterviewState.operation_token: claim_token,
                    AdaptiveInterviewState.operation_expires_at: lease,
                    AdaptiveInterviewState.finalization_status: "processing",
                    AdaptiveInterviewState.updated_at: now,
                },
                synchronize_session=False,
            )
            if claimed == 1:
                db.commit()
                return FinalizationClaim(claim_token=claim_token)
            db.rollback()

        if time.monotonic() >= deadline:
            raise AdaptiveOperationConflict("Interview finalization is still processing; retry shortly.")
        time.sleep(CLAIM_POLL_SECONDS)


def checkpoint_finalization(
    db: DBSession,
    *,
    session_id: int,
    claim_token: str,
    payload: dict[str, Any],
    usage: Optional[dict[str, Any]] = None,
) -> None:
    """Durably fence a completed model score before applying final effects."""
    now = datetime.utcnow()
    values = {
        AdaptiveInterviewState.finalization_payload: payload,
        AdaptiveInterviewState.updated_at: now,
    }
    if usage is not None:
        values[AdaptiveInterviewState.usage] = usage
    try:
        updated = db.query(AdaptiveInterviewState).filter(
            AdaptiveInterviewState.session_id == session_id,
            AdaptiveInterviewState.operation_kind == "finalize",
            AdaptiveInterviewState.operation_token == claim_token,
        ).update(values, synchronize_session=False)
        if updated != 1:
            raise AdaptiveOperationConflict("Finalization claim is no longer valid.")
        db.commit()
    except Exception:
        db.rollback()
        raise


def finalize_interview(
    db: DBSession,
    *,
    session_id: int,
    claim_token: str,
    payload: dict[str, Any],
    usage: dict,
    metrics: dict,
    transcript: list,
) -> dict[str, Any]:
    """Atomically reconcile report/progress/profile/session/final snapshot."""
    now = datetime.utcnow()
    try:
        state = db.query(AdaptiveInterviewState).filter(
            AdaptiveInterviewState.session_id == session_id,
            AdaptiveInterviewState.operation_kind == "finalize",
            AdaptiveInterviewState.operation_token == claim_token,
        ).first()
        session = db.query(Session).filter(Session.id == session_id).first()
        if not state or not session:
            raise AdaptiveOperationConflict("Finalization claim is no longer valid.")
        if session.status == "abandoned":
            raise AdaptiveOperationConflict("An abandoned interview cannot be completed.")

        report = db.query(StrictReport).filter(StrictReport.session_id == session_id).first()
        if report is None:
            report = StrictReport(
                session_id=session_id,
                mode="interview",
                overall_score=payload["overall_score"],
                category_scores=payload["category_scores"],
                top_actions=payload["top_actions"],
                strengths=payload["strengths"],
                confidence_note=payload["confidence_note"],
                summary=payload.get("summary", ""),
            )
            db.add(report)
            db.flush()
        elif report.mode != "interview":
            raise AdaptiveOperationConflict("The session already has an incompatible report.")
        else:
            # Existing reports are canonical for repair retries.
            payload = {
                **payload,
                "mode": report.mode,
                "overall_score": report.overall_score,
                "category_scores": dict(report.category_scores or {}),
                "top_actions": list(report.top_actions or []),
                "strengths": list(report.strengths or []),
                "confidence_note": report.confidence_note,
                "summary": report.summary,
                "metrics": metrics,
            }

        expected_scores = {
            name: round(float(value) / 10.0, 1)
            for name, value in payload["category_scores"].items()
            if value is not None
        }
        expected_scores["interview_overall"] = round(float(payload["overall_score"]) / 10.0, 1)
        for skill_name, value in expected_scores.items():
            rows = db.query(SkillScore).filter(
                SkillScore.session_id == session_id,
                SkillScore.category == "interview",
                SkillScore.skill_name == skill_name,
            ).order_by(SkillScore.id.asc()).all()
            if rows:
                rows[0].score = value
                for duplicate in rows[1:]:
                    db.delete(duplicate)
            else:
                db.add(SkillScore(
                    session_id=session_id,
                    category="interview",
                    skill_name=skill_name,
                    score=value,
                ))

        profile = db.query(UserProfile).first()
        if profile is None:
            profile = UserProfile(id=1)
            db.add(profile)
            db.flush()
        weaknesses = list(profile.weaknesses or [])
        for action in payload.get("top_actions", []):
            tag = f"[interview] {action}"
            if tag not in weaknesses:
                weaknesses.append(tag)
        profile.weaknesses = weaknesses[-15:]
        profile.updated_at = now

        if session.status == "active":
            session.status = "completed"
            session.end_time = now
            session.transcript = transcript
            if session.start_time:
                session.duration_seconds = int((now - session.start_time).total_seconds())
        elif session.status != "completed":
            raise AdaptiveOperationConflict("Interview cannot be finalized from its current state.")
        session.progress_eligible = True

        state.usage = usage
        state.metrics = metrics
        state.transcript = transcript
        state.final_report = payload
        state.finalization_payload = None
        state.finalization_status = "completed"
        state.operation_kind = None
        state.operation_token = None
        state.operation_expires_at = None
        state.state_version = int(state.state_version or 0) + 1
        state.updated_at = now
        db.commit()
        return dict(payload)
    except Exception:
        db.rollback()
        raise


def release_finalization(db: DBSession, session_id: int, claim_token: str) -> None:
    """Make a failed scoring attempt immediately retryable."""
    now = datetime.utcnow()
    try:
        db.query(AdaptiveInterviewState).filter(
            AdaptiveInterviewState.session_id == session_id,
            AdaptiveInterviewState.operation_kind == "finalize",
            AdaptiveInterviewState.operation_token == claim_token,
        ).update(
            {
                AdaptiveInterviewState.operation_kind: None,
                AdaptiveInterviewState.operation_token: None,
                AdaptiveInterviewState.operation_expires_at: None,
                AdaptiveInterviewState.finalization_status: "failed",
                AdaptiveInterviewState.updated_at: now,
            },
            synchronize_session=False,
        )
        db.commit()
    except Exception:
        db.rollback()


def abandon_interview(db: DBSession, session_id: int, transcript: list) -> dict[str, Any]:
    """Atomically abandon an idle active interview; repeated abandon is idempotent."""
    now = datetime.utcnow()
    try:
        state = db.query(AdaptiveInterviewState).filter(
            AdaptiveInterviewState.session_id == session_id
        ).first()
        session = db.query(Session).filter(Session.id == session_id).first()
        if not state or not session:
            raise AdaptiveOperationConflict("Interview session not found.")
        if session.status == "completed":
            raise AdaptiveOperationConflict("A completed interview cannot be abandoned.")
        if session.status == "abandoned":
            return {"session_id": session_id, "status": "abandoned", "report": None}
        if state.operation_kind and state.operation_expires_at and state.operation_expires_at > now:
            raise AdaptiveOperationConflict("Another interview operation is still processing; retry shortly.")
        session.status = "abandoned"
        session.end_time = now
        session.transcript = transcript
        if session.start_time:
            session.duration_seconds = int((now - session.start_time).total_seconds())
        state.transcript = transcript
        state.operation_kind = None
        state.operation_token = None
        state.operation_expires_at = None
        state.state_version = int(state.state_version or 0) + 1
        state.updated_at = now
        db.commit()
        return {"session_id": session_id, "status": "abandoned", "report": None}
    except Exception:
        db.rollback()
        raise
