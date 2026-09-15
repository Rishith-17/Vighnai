"""Durable Aadhar/fundamentals section and finalization store."""

from __future__ import annotations

import hashlib
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DBSession

from app.azure_pronunciation import aggregate_pronunciation
from app.models import (
    AadharSection,
    AadharSessionState,
    Session,
    SkillScore,
    StrictReport,
    UserProfile,
)
from app.repositories import (
    MIN_PARTICIPANT_SPEAKING_SECONDS,
    MIN_PARTICIPANT_WORDS,
    has_meaningful_participant_evidence,
    has_sufficient_participant_substance,
)
from app.speech_analysis import aggregate_speech_metrics

SECTION_LEASE_SECONDS = 300.0
FINALIZATION_LEASE_SECONDS = 90.0
CLAIM_WAIT_SECONDS = 10.0
CLAIM_POLL_SECONDS = 0.05


class AadharOperationConflict(ValueError):
    """A durable section/finalization operation conflicts with stored state."""


@dataclass(frozen=True)
class SectionClaim:
    replay_response: Optional[dict[str, Any]] = None
    claim_token: Optional[str] = None
    checkpointed_transcript: Optional[str] = None
    checkpointed_local_metrics: Optional[dict[str, Any]] = None
    checkpointed_pronunciation: Optional[dict[str, Any]] = None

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


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def create_session_with_state(db: DBSession, topic: str = "Spoken English fundamentals") -> Session:
    """Atomically create a canonical fundamentals session and durable state."""
    session = Session(
        session_type="fundamentals",
        topic=(topic or "Spoken English fundamentals")[:200],
        difficulty_level=3,
        transcript=[],
    )
    try:
        db.add(session)
        db.flush()
        db.add(AadharSessionState(session_id=session.id))
        db.commit()
        db.refresh(session)
        return session
    except Exception:
        db.rollback()
        raise


def ensure_state(db: DBSession, session_id: int) -> tuple[Session, AadharSessionState]:
    session = db.query(Session).filter(Session.id == session_id).first()
    if not session or session.session_type != "fundamentals":
        raise AadharOperationConflict("Fundamentals session not found.")
    state = db.query(AadharSessionState).filter(AadharSessionState.session_id == session_id).first()
    if state is None:
        state = AadharSessionState(session_id=session_id)
        db.add(state)
        try:
            db.commit()
            db.refresh(state)
        except IntegrityError:
            db.rollback()
            state = db.query(AadharSessionState).filter(AadharSessionState.session_id == session_id).one()
    return session, state


def claim_section(
    db: DBSession,
    session_id: int,
    client_section_id: str,
    request_sha256: str,
    *,
    wait_seconds: float = CLAIM_WAIT_SECONDS,
) -> SectionClaim:
    """Claim one section or return its cached response without provider calls."""
    deadline = time.monotonic() + wait_seconds
    while True:
        db.rollback()
        db.expire_all()
        session, state = ensure_state(db, session_id)
        if session.status != "active":
            raise AadharOperationConflict("Fundamentals session is not active.")
        now = datetime.utcnow()
        if (
            state.operation_kind == "finalize"
            and state.operation_expires_at
            and state.operation_expires_at > now
        ):
            raise AadharOperationConflict("Fundamentals finalization is processing; retry shortly.")

        section = db.query(AadharSection).filter(
            AadharSection.session_id == session_id,
            AadharSection.client_section_id == client_section_id,
        ).first()
        if section is None:
            db.add(AadharSection(
                session_id=session_id,
                client_section_id=client_section_id,
                request_sha256=request_sha256,
                status="pending",
            ))
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
            continue
        if section.request_sha256 != request_sha256:
            raise AadharOperationConflict(
                "client_section_id was already used for different audio."
            )
        if section.status == "completed" and section.replay_response is not None:
            return SectionClaim(replay_response=dict(section.replay_response))

        db.query(AadharSection).filter(
            AadharSection.session_id == session_id,
            AadharSection.status == "processing",
            AadharSection.lease_expires_at <= now,
        ).update(
            {
                AadharSection.status: "pending",
                AadharSection.claim_token: None,
                AadharSection.lease_expires_at: None,
                AadharSection.updated_at: now,
            },
            synchronize_session=False,
        )
        other_processing = db.query(AadharSection.id).filter(
            AadharSection.session_id == session_id,
            AadharSection.status == "processing",
            AadharSection.id != section.id,
        ).first()
        lease_expired = section.lease_expires_at is None or section.lease_expires_at <= now
        if other_processing is None and (section.status != "processing" or lease_expired):
            token = uuid.uuid4().hex
            updated = db.query(AadharSection).filter(
                AadharSection.id == section.id,
                AadharSection.status != "completed",
                or_(
                    AadharSection.status != "processing",
                    AadharSection.lease_expires_at.is_(None),
                    AadharSection.lease_expires_at <= now,
                ),
            ).update(
                {
                    AadharSection.status: "processing",
                    AadharSection.claim_token: token,
                    AadharSection.lease_expires_at: now + timedelta(seconds=SECTION_LEASE_SECONDS),
                    AadharSection.attempts: AadharSection.attempts + 1,
                    AadharSection.safe_error: None,
                    AadharSection.updated_at: now,
                },
                synchronize_session=False,
            )
            if updated == 1:
                try:
                    db.commit()
                    return SectionClaim(
                        claim_token=token,
                        checkpointed_transcript=section.transcript,
                        checkpointed_local_metrics=(
                            dict(section.local_metrics) if section.local_metrics is not None else None
                        ),
                        checkpointed_pronunciation=(
                            dict(section.pronunciation) if section.pronunciation is not None else None
                        ),
                    )
                except IntegrityError:
                    db.rollback()
            else:
                db.rollback()

        if time.monotonic() >= deadline:
            raise AadharOperationConflict("Another fundamentals section is processing; retry shortly.")
        time.sleep(CLAIM_POLL_SECONDS)


def checkpoint_transcript(
    db: DBSession,
    *,
    session_id: int,
    client_section_id: str,
    claim_token: str,
    transcript: str,
) -> None:
    """Persist canonical Sarvam text before secondary analysis can fail."""
    updated = db.query(AadharSection).filter(
        AadharSection.session_id == session_id,
        AadharSection.client_section_id == client_section_id,
        AadharSection.status == "processing",
        AadharSection.claim_token == claim_token,
    ).update(
        {
            AadharSection.transcript: str(transcript or ""),
            AadharSection.updated_at: datetime.utcnow(),
        },
        synchronize_session=False,
    )
    if updated != 1:
        db.rollback()
        raise AadharOperationConflict("Fundamentals section ownership was lost.")
    db.commit()


def checkpoint_analysis(
    db: DBSession,
    *,
    session_id: int,
    client_section_id: str,
    claim_token: str,
    local_metrics: Optional[dict[str, Any]],
    pronunciation: Optional[dict[str, Any]],
) -> None:
    """Checkpoint each completed provider call independently for safe retries."""
    values: dict[Any, Any] = {AadharSection.updated_at: datetime.utcnow()}
    if local_metrics is not None:
        values[AadharSection.local_metrics] = dict(local_metrics)
    if pronunciation is not None:
        values[AadharSection.pronunciation] = dict(pronunciation)
    updated = db.query(AadharSection).filter(
        AadharSection.session_id == session_id,
        AadharSection.client_section_id == client_section_id,
        AadharSection.status == "processing",
        AadharSection.claim_token == claim_token,
    ).update(
        values,
        synchronize_session=False,
    )
    if updated != 1:
        db.rollback()
        raise AadharOperationConflict("Fundamentals section ownership was lost.")
    db.commit()


def completed_sections(db: DBSession, session_id: int) -> list[AadharSection]:
    return db.query(AadharSection).filter(
        AadharSection.session_id == session_id,
        AadharSection.status == "completed",
    ).order_by(AadharSection.id.asc()).all()


def _transcript(rows: list[AadharSection]) -> list[dict[str, Any]]:
    return [
        {
            "role": "user",
            "text": str(row.transcript or ""),
            "timestamp": row.updated_at.isoformat() if row.updated_at else datetime.utcnow().isoformat(),
            "client_section_id": row.client_section_id,
        }
        for row in rows
        if str(row.transcript or "").strip()
    ]


def durable_evidence(db: DBSession, session_id: int) -> tuple[list[AadharSection], list[dict], dict, dict]:
    rows = completed_sections(db, session_id)
    transcript = _transcript(rows)
    metrics = aggregate_speech_metrics([dict(row.local_metrics or {}) for row in rows]).to_dict()
    pronunciation_items: list[dict[str, Any]] = []
    for row in rows:
        evidence = dict(row.pronunciation or {})
        evidence["section_id"] = row.client_section_id
        pronunciation_items.append(evidence)
    pronunciation = aggregate_pronunciation(pronunciation_items)
    return rows, transcript, metrics, pronunciation


def complete_section(
    db: DBSession,
    *,
    session_id: int,
    client_section_id: str,
    claim_token: str,
    local_metrics: dict[str, Any],
    pronunciation: dict[str, Any],
    response: dict[str, Any],
) -> dict[str, Any]:
    """Commit section evidence, canonical transcript, and replay atomically."""
    try:
        row = db.query(AadharSection).filter(
            AadharSection.session_id == session_id,
            AadharSection.client_section_id == client_section_id,
            AadharSection.status == "processing",
            AadharSection.claim_token == claim_token,
        ).first()
        session = db.query(Session).filter(
            Session.id == session_id,
            Session.session_type == "fundamentals",
            Session.status == "active",
        ).first()
        if row is None or session is None:
            raise AadharOperationConflict("Fundamentals section ownership was lost.")
        row.local_metrics = dict(local_metrics or {})
        row.pronunciation = dict(pronunciation or {})
        row.status = "completed"
        row.claim_token = None
        row.lease_expires_at = None
        row.safe_error = None
        row.updated_at = datetime.utcnow()
        db.flush()

        rows, transcript, metrics, _aggregate_pronunciation = durable_evidence(db, session_id)
        payload = {
            **response,
            "client_section_id": client_section_id,
            "replayed": False,
            "metrics": metrics,
            "pronunciation": dict(pronunciation or {}),
            "word_count": metrics.get("word_count", 0),
            "duration_seconds": metrics.get("duration_seconds", 0.0),
            "words_per_minute": metrics.get("words_per_minute", 0.0),
            "pace_verdict": metrics.get("pace_verdict", "unknown"),
            "filler_count": metrics.get("filler_count", 0),
        }
        row.replay_response = payload
        session.transcript = transcript
        db.commit()
        return payload
    except Exception:
        db.rollback()
        raise


def release_section(
    db: DBSession,
    session_id: int,
    client_section_id: str,
    claim_token: str,
    error_code: str,
) -> None:
    """Release a failed claim while retaining any checkpointed Sarvam text."""
    try:
        db.query(AadharSection).filter(
            AadharSection.session_id == session_id,
            AadharSection.client_section_id == client_section_id,
            AadharSection.claim_token == claim_token,
        ).update(
            {
                AadharSection.status: "pending",
                AadharSection.claim_token: None,
                AadharSection.lease_expires_at: None,
                AadharSection.safe_error: str(error_code or "processing_error")[:200],
                AadharSection.updated_at: datetime.utcnow(),
            },
            synchronize_session=False,
        )
        db.commit()
    except Exception:
        db.rollback()


def claim_finalization(
    db: DBSession,
    session_id: int,
    *,
    wait_seconds: float = CLAIM_WAIT_SECONDS,
) -> FinalizationClaim:
    deadline = time.monotonic() + wait_seconds
    while True:
        db.rollback()
        db.expire_all()
        session, state = ensure_state(db, session_id)
        if session.status == "completed" and state.final_report:
            return FinalizationClaim(replay_response=dict(state.final_report))
        if session.status not in {"active", "completed"}:
            raise AadharOperationConflict("Fundamentals session cannot be finalized.")
        now = datetime.utcnow()
        processing = db.query(AadharSection.id).filter(
            AadharSection.session_id == session_id,
            AadharSection.status == "processing",
            AadharSection.lease_expires_at > now,
        ).first()
        available = (
            state.operation_kind is None
            or state.operation_expires_at is None
            or state.operation_expires_at <= now
        )
        if not processing and available:
            token = uuid.uuid4().hex
            updated = db.query(AadharSessionState).filter(
                AadharSessionState.session_id == session_id,
                or_(
                    AadharSessionState.operation_kind.is_(None),
                    AadharSessionState.operation_expires_at.is_(None),
                    AadharSessionState.operation_expires_at <= now,
                ),
            ).update(
                {
                    AadharSessionState.operation_kind: "finalize",
                    AadharSessionState.operation_token: token,
                    AadharSessionState.operation_expires_at: now + timedelta(seconds=FINALIZATION_LEASE_SECONDS),
                    AadharSessionState.finalization_status: "processing",
                    AadharSessionState.updated_at: now,
                },
                synchronize_session=False,
            )
            if updated == 1:
                db.commit()
                return FinalizationClaim(
                    claim_token=token,
                    checkpoint_payload=dict(state.finalization_payload) if state.finalization_payload else None,
                )
            db.rollback()
        if time.monotonic() >= deadline:
            raise AadharOperationConflict("Fundamentals finalization is processing; retry shortly.")
        time.sleep(CLAIM_POLL_SECONDS)


def checkpoint_finalization(
    db: DBSession, *, session_id: int, claim_token: str, payload: dict[str, Any]
) -> None:
    updated = db.query(AadharSessionState).filter(
        AadharSessionState.session_id == session_id,
        AadharSessionState.operation_kind == "finalize",
        AadharSessionState.operation_token == claim_token,
    ).update(
        {
            AadharSessionState.finalization_payload: payload,
            AadharSessionState.updated_at: datetime.utcnow(),
        },
        synchronize_session=False,
    )
    if updated != 1:
        db.rollback()
        raise AadharOperationConflict("Fundamentals finalization ownership was lost.")
    db.commit()


def finalize_session(
    db: DBSession,
    *,
    session_id: int,
    claim_token: str,
    payload: dict[str, Any],
    transcript: list[dict],
    metrics: dict[str, Any],
) -> dict[str, Any]:
    """Atomically persist report, skills, profile, session, and replay payload."""
    now = datetime.utcnow()
    try:
        state = db.query(AadharSessionState).filter(
            AadharSessionState.session_id == session_id,
            AadharSessionState.operation_kind == "finalize",
            AadharSessionState.operation_token == claim_token,
        ).first()
        session = db.query(Session).filter(Session.id == session_id).first()
        if state is None or session is None or session.session_type != "fundamentals":
            raise AadharOperationConflict("Fundamentals finalization ownership was lost.")
        if not has_meaningful_participant_evidence(transcript) or not has_sufficient_participant_substance(
            transcript, float(metrics.get("duration_seconds") or 0.0)
        ):
            raise AadharOperationConflict(
                f"Please speak for a little longer — at least {MIN_PARTICIPANT_WORDS} words or "
                f"{int(MIN_PARTICIPANT_SPEAKING_SECONDS)} seconds are needed."
            )

        report = db.query(StrictReport).filter(StrictReport.session_id == session_id).first()
        if report is None:
            report = StrictReport(session_id=session_id, mode="fundamentals")
            db.add(report)
        elif report.mode != "fundamentals":
            raise AadharOperationConflict("The session already has an incompatible report.")
        report.overall_score = payload["overall_score"]
        report.category_scores = payload["category_scores"]
        report.top_actions = payload["top_actions"]
        report.strengths = payload["strengths"]
        report.confidence_note = payload["confidence_note"]
        report.summary = payload.get("summary", "")
        report.metrics = metrics
        report.pronunciation_assessment = payload.get("pronunciation_assessment")
        report.vocabulary_recommendations = payload.get("vocabulary_recommendations", [])
        report.report_payload = payload

        expected = {
            name: round(float(value) / 10.0, 1)
            for name, value in payload["category_scores"].items()
            if value is not None
        }
        expected["fundamentals_overall"] = round(float(payload["overall_score"]) / 10.0, 1)
        for skill_name, value in expected.items():
            rows = db.query(SkillScore).filter(
                SkillScore.session_id == session_id,
                SkillScore.category == "english",
                SkillScore.skill_name == skill_name,
            ).order_by(SkillScore.id.asc()).all()
            if rows:
                rows[0].score = value
                for duplicate in rows[1:]:
                    db.delete(duplicate)
            else:
                db.add(SkillScore(
                    session_id=session_id,
                    category="english",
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
            tag = f"[fundamentals] {action}"
            if tag not in weaknesses:
                weaknesses.append(tag)
        profile.weaknesses = weaknesses[-15:]
        profile.updated_at = now

        session.status = "completed"
        session.progress_eligible = True
        session.end_time = session.end_time or now
        session.transcript = transcript
        session.duration_seconds = int(round(float(metrics.get("duration_seconds") or 0.0)))
        state.final_report = payload
        state.finalization_payload = None
        state.finalization_status = "completed"
        state.operation_kind = None
        state.operation_token = None
        state.operation_expires_at = None
        state.updated_at = now
        db.commit()
        return dict(payload)
    except Exception:
        db.rollback()
        raise


def release_finalization(db: DBSession, session_id: int, claim_token: str) -> None:
    try:
        db.query(AadharSessionState).filter(
            AadharSessionState.session_id == session_id,
            AadharSessionState.operation_token == claim_token,
        ).update(
            {
                AadharSessionState.operation_kind: None,
                AadharSessionState.operation_token: None,
                AadharSessionState.operation_expires_at: None,
                AadharSessionState.finalization_status: "failed",
                AadharSessionState.updated_at: datetime.utcnow(),
            },
            synchronize_session=False,
        )
        db.commit()
    except Exception:
        db.rollback()
