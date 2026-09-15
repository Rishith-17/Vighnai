"""Durable state, idempotency, and finalization helpers for Tark sessions.

This module intentionally owns only project-defense persistence. It follows the
same proven lease/replay shape as Mulaqat while keeping Aadhar and Mulaqat
schemas and state contracts completely separate.
"""

from __future__ import annotations

import hashlib
import hmac
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DBSession

from app.models import Session, SkillScore, StrictReport, TarkSessionState, TarkTurn, UserProfile
from app.repositories import (
    MIN_PARTICIPANT_SPEAKING_SECONDS,
    MIN_PARTICIPANT_WORDS,
    has_meaningful_participant_evidence,
    has_sufficient_participant_substance,
)

TURN_LEASE_SECONDS = 300
FINALIZATION_LEASE_SECONDS = 300
CLAIM_WAIT_SECONDS = 20.0
CLAIM_POLL_SECONDS = 0.03


class TarkOperationConflict(ValueError):
    """Raised when a Tark lifecycle operation cannot safely proceed."""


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
    checkpoint_payload: Optional[dict[str, Any]] = None

    @property
    def is_replay(self) -> bool:
        return self.replay_response is not None


def hash_access_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_access_token(db: DBSession, session_id: int, token: str) -> bool:
    state = db.query(TarkSessionState).filter(TarkSessionState.session_id == session_id).first()
    return bool(state and token and hmac.compare_digest(state.access_token_hash, hash_access_token(token)))


def create_tark_session(
    db: DBSession,
    *,
    topic: str,
    intensity: int,
    access_token_hash: str,
    config: dict[str, Any],
    orchestrator_state: dict[str, Any],
    coverage: dict[str, Any],
    defense_maturity: dict[str, Any],
    usage: dict[str, Any],
    metrics: dict[str, Any],
    transcript: list[dict[str, Any]],
) -> tuple[Session, TarkSessionState]:
    """Atomically create the canonical project-defense session and snapshot."""
    session = Session(
        session_type="project_defense",
        topic=topic,
        difficulty_level=intensity,
        transcript=transcript,
    )
    try:
        db.add(session)
        db.flush()
        state = TarkSessionState(
            session_id=session.id,
            schema_version=1,
            access_token_hash=access_token_hash,
            state_version=0,
            config=config,
            orchestrator_state=orchestrator_state,
            coverage=coverage,
            defense_maturity=defense_maturity,
            claims=[],
            usage=usage,
            metrics=metrics,
            transcript=transcript,
        )
        db.add(state)
        db.commit()
        db.refresh(session)
        db.refresh(state)
        return session, state
    except Exception:
        db.rollback()
        raise


def get_state(db: DBSession, session_id: int) -> Optional[TarkSessionState]:
    return db.query(TarkSessionState).filter(TarkSessionState.session_id == session_id).first()


def _session_and_state(db: DBSession, session_id: int) -> tuple[Session, TarkSessionState]:
    session = db.query(Session).filter(Session.id == session_id).first()
    state = get_state(db, session_id)
    if not session or session.session_type != "project_defense" or not state:
        raise TarkOperationConflict("Tark session not found.")
    return session, state


def claim_turn(
    db: DBSession,
    *,
    session_id: int,
    client_turn_id: str,
    request_hash: str,
    turn_kind: str,
    wait_seconds: float = CLAIM_WAIT_SECONDS,
) -> TurnClaim:
    """Claim one speech submission, or return an exact completed replay."""
    deadline = time.monotonic() + wait_seconds
    while True:
        db.rollback()
        db.expire_all()
        session, state = _session_and_state(db, session_id)
        if session.status != "active":
            raise TarkOperationConflict("Tark session is not active.")

        turn = db.query(TarkTurn).filter(
            TarkTurn.session_id == session_id,
            TarkTurn.client_turn_id == client_turn_id,
        ).first()
        if turn is None:
            db.add(TarkTurn(
                session_id=session_id,
                client_turn_id=client_turn_id,
                request_hash=request_hash,
                turn_kind=turn_kind,
                status="pending",
            ))
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
            continue
        if turn.request_hash != request_hash or turn.turn_kind != turn_kind:
            raise TarkOperationConflict("client_turn_id was already used for a different Tark submission.")
        if turn.status == "completed" and turn.response is not None:
            return TurnClaim(replay_response=dict(turn.response))

        now = datetime.utcnow()
        turn_available = turn.status != "processing" or not turn.lease_expires_at or turn.lease_expires_at <= now
        state_available = (
            state.operation_kind is None
            or state.operation_expires_at is None
            or state.operation_expires_at <= now
        )
        if turn_available and state_available:
            claim_token = uuid.uuid4().hex
            lease = now + timedelta(seconds=TURN_LEASE_SECONDS)
            db.query(TarkTurn).filter(
                TarkTurn.session_id == session_id,
                TarkTurn.status == "processing",
                TarkTurn.lease_expires_at <= now,
            ).update(
                {
                    TarkTurn.status: "stale",
                    TarkTurn.claim_token: None,
                    TarkTurn.updated_at: now,
                },
                synchronize_session=False,
            )
            claimed_state = db.query(TarkSessionState).filter(
                TarkSessionState.session_id == session_id,
                or_(
                    TarkSessionState.operation_kind.is_(None),
                    TarkSessionState.operation_expires_at.is_(None),
                    TarkSessionState.operation_expires_at <= now,
                ),
            ).update(
                {
                    TarkSessionState.operation_kind: "turn",
                    TarkSessionState.operation_token: claim_token,
                    TarkSessionState.operation_expires_at: lease,
                    TarkSessionState.updated_at: now,
                },
                synchronize_session=False,
            )
            if claimed_state == 1:
                claimed_turn = db.query(TarkTurn).filter(
                    TarkTurn.id == turn.id,
                    TarkTurn.status != "completed",
                ).update(
                    {
                        TarkTurn.status: "processing",
                        TarkTurn.claim_token: claim_token,
                        TarkTurn.base_state_version: int(state.state_version or 0),
                        TarkTurn.lease_expires_at: lease,
                        TarkTurn.attempt_count: int(turn.attempt_count or 0) + 1,
                        TarkTurn.updated_at: now,
                    },
                    synchronize_session=False,
                )
                if claimed_turn == 1:
                    db.commit()
                    return TurnClaim(claim_token=claim_token, base_state_version=int(state.state_version or 0))
            db.rollback()

        if time.monotonic() >= deadline:
            raise TarkOperationConflict("Another Tark operation is still processing; retry shortly.")
        time.sleep(CLAIM_POLL_SECONDS)


def complete_turn(
    db: DBSession,
    *,
    session_id: int,
    client_turn_id: str,
    claim_token: str,
    base_state_version: int,
    snapshot: dict[str, Any],
    response: dict[str, Any],
) -> None:
    """Atomically commit a Tark snapshot, transcript, and replay response."""
    now = datetime.utcnow()
    try:
        updated_state = db.query(TarkSessionState).filter(
            TarkSessionState.session_id == session_id,
            TarkSessionState.state_version == base_state_version,
            TarkSessionState.operation_kind == "turn",
            TarkSessionState.operation_token == claim_token,
        ).update(
            {
                TarkSessionState.config: snapshot["config"],
                TarkSessionState.orchestrator_state: snapshot["orchestrator_state"],
                TarkSessionState.coverage: snapshot["coverage"],
                TarkSessionState.defense_maturity: snapshot["defense_maturity"],
                TarkSessionState.claims: snapshot["claims"],
                TarkSessionState.usage: snapshot["usage"],
                TarkSessionState.metrics: snapshot["metrics"],
                TarkSessionState.transcript: snapshot["transcript"],
                TarkSessionState.state_version: TarkSessionState.state_version + 1,
                TarkSessionState.operation_kind: None,
                TarkSessionState.operation_token: None,
                TarkSessionState.operation_expires_at: None,
                TarkSessionState.updated_at: now,
            },
            synchronize_session=False,
        )
        updated_session = db.query(Session).filter(
            Session.id == session_id,
            Session.status == "active",
        ).update({Session.transcript: snapshot["transcript"]}, synchronize_session=False)
        updated_turn = db.query(TarkTurn).filter(
            TarkTurn.session_id == session_id,
            TarkTurn.client_turn_id == client_turn_id,
            TarkTurn.status == "processing",
            TarkTurn.claim_token == claim_token,
        ).update(
            {
                TarkTurn.status: "completed",
                TarkTurn.response: response,
                TarkTurn.claim_token: None,
                TarkTurn.lease_expires_at: None,
                TarkTurn.updated_at: now,
            },
            synchronize_session=False,
        )
        if updated_state != 1 or updated_session != 1 or updated_turn != 1:
            raise TarkOperationConflict("Tark state changed while this submission was processing.")
        db.commit()
    except Exception:
        db.rollback()
        raise


def release_turn(db: DBSession, session_id: int, client_turn_id: str, claim_token: str) -> None:
    """Release a failed claim while retaining its idempotency key for retry."""
    now = datetime.utcnow()
    try:
        db.query(TarkSessionState).filter(
            TarkSessionState.session_id == session_id,
            TarkSessionState.operation_kind == "turn",
            TarkSessionState.operation_token == claim_token,
        ).update(
            {
                TarkSessionState.operation_kind: None,
                TarkSessionState.operation_token: None,
                TarkSessionState.operation_expires_at: None,
                TarkSessionState.updated_at: now,
            },
            synchronize_session=False,
        )
        db.query(TarkTurn).filter(
            TarkTurn.session_id == session_id,
            TarkTurn.client_turn_id == client_turn_id,
            TarkTurn.claim_token == claim_token,
        ).update(
            {
                TarkTurn.status: "pending",
                TarkTurn.claim_token: None,
                TarkTurn.lease_expires_at: None,
                TarkTurn.updated_at: now,
            },
            synchronize_session=False,
        )
        db.commit()
    except Exception:
        db.rollback()


def persist_snapshot(db: DBSession, session_id: int, snapshot: dict[str, Any]) -> None:
    """Persist a non-audio phase transition such as presentation → panel review."""
    now = datetime.utcnow()
    try:
        state = get_state(db, session_id)
        session = db.query(Session).filter(Session.id == session_id).first()
        if not state or not session or session.status != "active":
            raise TarkOperationConflict("Tark session is not active.")
        state.config = snapshot["config"]
        state.orchestrator_state = snapshot["orchestrator_state"]
        state.coverage = snapshot["coverage"]
        state.defense_maturity = snapshot["defense_maturity"]
        state.claims = snapshot["claims"]
        state.usage = snapshot["usage"]
        state.metrics = snapshot["metrics"]
        state.transcript = snapshot["transcript"]
        state.state_version = int(state.state_version or 0) + 1
        state.updated_at = now
        session.transcript = snapshot["transcript"]
        db.commit()
    except Exception:
        db.rollback()
        raise


def claim_finalization(db: DBSession, session_id: int) -> FinalizationClaim:
    session, state = _session_and_state(db, session_id)
    if session.status == "abandoned":
        raise TarkOperationConflict("An abandoned Tark session cannot be completed.")
    if session.status == "completed" and state.final_report:
        return FinalizationClaim(replay_response=dict(state.final_report))
    now = datetime.utcnow()
    available = (
        state.operation_kind is None
        or state.operation_expires_at is None
        or state.operation_expires_at <= now
    )
    if not available:
        raise TarkOperationConflict("Another Tark operation is still processing; retry shortly.")
    claim_token = uuid.uuid4().hex
    claimed = db.query(TarkSessionState).filter(
        TarkSessionState.session_id == session_id,
        or_(
            TarkSessionState.operation_kind.is_(None),
            TarkSessionState.operation_expires_at.is_(None),
            TarkSessionState.operation_expires_at <= now,
        ),
    ).update(
        {
            TarkSessionState.operation_kind: "finalize",
            TarkSessionState.operation_token: claim_token,
            TarkSessionState.operation_expires_at: now + timedelta(seconds=FINALIZATION_LEASE_SECONDS),
            TarkSessionState.finalization_status: "processing",
            TarkSessionState.updated_at: now,
        },
        synchronize_session=False,
    )
    if claimed != 1:
        db.rollback()
        raise TarkOperationConflict("Another Tark operation is still processing; retry shortly.")
    db.commit()
    return FinalizationClaim(
        claim_token=claim_token,
        checkpoint_payload=dict(state.finalization_payload) if state.finalization_payload else None,
    )


def checkpoint_finalization(db: DBSession, session_id: int, claim_token: str, payload: dict[str, Any]) -> None:
    updated = db.query(TarkSessionState).filter(
        TarkSessionState.session_id == session_id,
        TarkSessionState.operation_kind == "finalize",
        TarkSessionState.operation_token == claim_token,
    ).update(
        {
            TarkSessionState.finalization_payload: payload,
            TarkSessionState.updated_at: datetime.utcnow(),
        },
        synchronize_session=False,
    )
    if updated != 1:
        db.rollback()
        raise TarkOperationConflict("Tark finalization ownership was lost.")
    db.commit()


def finalize_tark(
    db: DBSession,
    *,
    session_id: int,
    claim_token: str,
    payload: dict[str, Any],
    transcript: list[dict[str, Any]],
    metrics: dict[str, Any],
) -> dict[str, Any]:
    """Atomically persist the report, progress projections, session, and replay."""
    now = datetime.utcnow()
    try:
        state = db.query(TarkSessionState).filter(
            TarkSessionState.session_id == session_id,
            TarkSessionState.operation_kind == "finalize",
            TarkSessionState.operation_token == claim_token,
        ).first()
        session = db.query(Session).filter(Session.id == session_id).first()
        if not state or not session or session.session_type != "project_defense":
            raise TarkOperationConflict("Tark finalization ownership was lost.")
        if not has_meaningful_participant_evidence(transcript) or not has_sufficient_participant_substance(
            transcript, float(metrics.get("duration_seconds") or 0.0)
        ):
            raise TarkOperationConflict(
                f"Please speak for a little longer — at least {MIN_PARTICIPANT_WORDS} words or "
                f"{int(MIN_PARTICIPANT_SPEAKING_SECONDS)} seconds are needed."
            )

        report = db.query(StrictReport).filter(StrictReport.session_id == session_id).first()
        if report is None:
            report = StrictReport(session_id=session_id, mode="project_defense")
            db.add(report)
        elif report.mode != "project_defense":
            raise TarkOperationConflict("The session already has an incompatible report.")
        report.overall_score = payload["overall_score"]
        report.category_scores = payload["category_scores"]
        report.top_actions = payload["top_actions"]
        report.strengths = payload["strengths"]
        report.confidence_note = payload["confidence_note"]
        report.summary = payload.get("summary", "")
        report.metrics = metrics
        report.report_payload = payload

        expected = {
            name: round(float(value) / 10.0, 1)
            for name, value in payload["category_scores"].items()
            if value is not None
        }
        expected["project_defense_overall"] = round(float(payload["overall_score"]) / 10.0, 1)
        for skill_name, value in expected.items():
            rows = db.query(SkillScore).filter(
                SkillScore.session_id == session_id,
                SkillScore.category == "public_speaking",
                SkillScore.skill_name == skill_name,
            ).order_by(SkillScore.id.asc()).all()
            if rows:
                rows[0].score = value
                for duplicate in rows[1:]:
                    db.delete(duplicate)
            else:
                db.add(SkillScore(
                    session_id=session_id,
                    category="public_speaking",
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
            tag = f"[project_defense] {action}"
            if tag not in weaknesses:
                weaknesses.append(tag)
        profile.weaknesses = weaknesses[-15:]
        profile.updated_at = now

        session.status = "completed"
        session.progress_eligible = True
        session.end_time = session.end_time or now
        session.transcript = transcript
        session.duration_seconds = int(round(float(metrics.get("duration_seconds") or 0.0)))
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
    try:
        db.query(TarkSessionState).filter(
            TarkSessionState.session_id == session_id,
            TarkSessionState.operation_token == claim_token,
        ).update(
            {
                TarkSessionState.operation_kind: None,
                TarkSessionState.operation_token: None,
                TarkSessionState.operation_expires_at: None,
                TarkSessionState.finalization_status: "failed",
                TarkSessionState.updated_at: datetime.utcnow(),
            },
            synchronize_session=False,
        )
        db.commit()
    except Exception:
        db.rollback()


def abandon_tark(db: DBSession, session_id: int, transcript: list[dict[str, Any]]) -> dict[str, Any]:
    now = datetime.utcnow()
    try:
        session, state = _session_and_state(db, session_id)
        if session.status == "completed":
            raise TarkOperationConflict("A completed Tark session cannot be abandoned.")
        if session.status == "abandoned":
            return {"session_id": session_id, "status": "abandoned", "report": None}
        if state.operation_kind and state.operation_expires_at and state.operation_expires_at > now:
            raise TarkOperationConflict("Another Tark operation is still processing; retry shortly.")
        session.status = "abandoned"
        session.end_time = now
        session.transcript = transcript
        session.duration_seconds = int(round(float((state.metrics or {}).get("duration_seconds") or 0.0)))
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
