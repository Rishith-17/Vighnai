"""Durable, replay-safe persistence for Honsla stage-performance rehearsal."""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as DBSession

from app.config import settings
from app.models import HonslaRecordingSection, HonslaScriptOperation, HonslaSessionState, Session
from app.speech_analysis import aggregate_speech_metrics

SECTION_LEASE_SECONDS = 300.0
OPERATION_LEASE_SECONDS = 120.0
WAIT_SECONDS = 5.0


class HonslaOperationConflict(ValueError):
    pass


@dataclass(frozen=True)
class Claim:
    claim_token: str | None = None
    replay_response: dict[str, Any] | None = None
    checkpoint: dict[str, Any] | None = None

    @property
    def is_replay(self) -> bool:
        return self.replay_response is not None


def sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def sha256_json(payload: dict[str, Any]) -> str:
    return sha256_bytes(json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def create_session(db: DBSession, *, stage_format: str, selected_language: str, practice_path: str) -> tuple[Session, HonslaSessionState]:
    session = Session(session_type="honsla_rehearsal", topic=stage_format[:200], difficulty_level=3, transcript=[])
    state = HonslaSessionState(
        stage_format=stage_format,
        selected_language=selected_language,
        practice_path=practice_path,
        rehearsal_phase="script_review" if practice_path == "generate_script" else "practice_workspace",
        retention_expires_at=datetime.utcnow() + timedelta(days=settings.honsla_retention_days),
    )
    try:
        db.add(session)
        db.flush()
        state.session_id = session.id
        db.add(state)
        db.commit()
        db.refresh(session)
        db.refresh(state)
        return session, state
    except Exception:
        db.rollback()
        raise


def get_session_state(db: DBSession, session_id: int) -> tuple[Session, HonslaSessionState]:
    session = db.query(Session).filter(Session.id == session_id, Session.session_type == "honsla_rehearsal").first()
    state = db.query(HonslaSessionState).filter(HonslaSessionState.session_id == session_id).first()
    if session is None or state is None:
        raise HonslaOperationConflict("Honsla rehearsal session not found.")
    return session, state


def set_script(db: DBSession, session_id: int, script: str) -> dict[str, Any]:
    _session, state = get_session_state(db, session_id)
    normalized = "\n".join(line.rstrip() for line in script.strip().splitlines()).strip()
    if not normalized:
        raise HonslaOperationConflict("A non-empty script is required.")
    if state.practice_path == "own_script":
        state.own_script = normalized
        source = "own_script"
    elif state.practice_path == "generate_script":
        state.generated_script = normalized
        source = "generated_script"
    else:
        raise HonslaOperationConflict("This rehearsal does not use a saved script.")
    db.commit()
    return {"script": normalized, "source": source}


def set_event_brief(db: DBSession, session_id: int, brief: dict[str, Any]) -> None:
    _session, state = get_session_state(db, session_id)
    if state.practice_path != "generate_script":
        raise HonslaOperationConflict("This rehearsal does not use generated scripts.")
    state.event_brief = dict(brief)
    db.commit()


def enter_practice_workspace(db: DBSession, session_id: int) -> None:
    session, state = get_session_state(db, session_id)
    if session.status != "active":
        raise HonslaOperationConflict("Honsla rehearsal is not active.")
    if state.practice_path != "generate_script":
        raise HonslaOperationConflict("This rehearsal does not require a script review step.")
    if not str(state.generated_script or "").strip():
        raise HonslaOperationConflict("Generate or save a script before starting rehearsal.")
    state.rehearsal_phase = "practice_workspace"
    db.commit()


def return_to_script_review(db: DBSession, session_id: int) -> None:
    session, state = get_session_state(db, session_id)
    if session.status != "active":
        raise HonslaOperationConflict("Honsla rehearsal is not active.")
    if state.practice_path != "generate_script":
        raise HonslaOperationConflict("This rehearsal does not have a generated-script review.")
    state.rehearsal_phase = "script_review"
    db.commit()


def _claim_row(db: DBSession, row: Any, *, content_hash: str, active_kind: str) -> Claim:
    if getattr(row, "request_sha256", getattr(row, "brief_sha256", None)) != content_hash:
        raise HonslaOperationConflict("This client operation ID was already used with different content.")
    if row.status == "completed" and row.replay_response is not None:
        return Claim(replay_response=dict(row.replay_response))
    now = datetime.utcnow()
    if row.status == "processing" and row.lease_expires_at and row.lease_expires_at > now:
        raise HonslaOperationConflict(f"Honsla {active_kind} is already processing; retry shortly.")
    token = uuid.uuid4().hex
    row.status = "processing"
    row.claim_token = token
    row.lease_expires_at = now + timedelta(seconds=SECTION_LEASE_SECONDS if active_kind == "recording" else OPERATION_LEASE_SECONDS)
    if hasattr(row, "attempts"):
        row.attempts = int(row.attempts or 0) + 1
    row.safe_error = None
    db.commit()
    checkpoint: dict[str, Any] = {}
    if getattr(row, "canonical_transcript", None) is not None:
        checkpoint["transcript"] = row.canonical_transcript
    if getattr(row, "local_metrics", None) is not None:
        checkpoint["local_metrics"] = dict(row.local_metrics or {})
    if getattr(row, "pronunciation_evidence", None) is not None:
        checkpoint["pronunciation"] = dict(row.pronunciation_evidence or {})
    if isinstance(getattr(row, "replay_response", None), dict):
        checkpoint.update(dict(row.replay_response))
    return Claim(claim_token=token, checkpoint=checkpoint or None)


def claim_section(db: DBSession, session_id: int, client_section_id: str, request_sha256: str) -> Claim:
    session, state = get_session_state(db, session_id)
    if session.status != "active":
        raise HonslaOperationConflict("Honsla rehearsal is not active.")
    if state.practice_path == "generate_script" and state.rehearsal_phase != "practice_workspace":
        raise HonslaOperationConflict("Review your script and enter the rehearsal workspace before recording.")
    row = db.query(HonslaRecordingSection).filter(
        HonslaRecordingSection.session_id == session_id,
        HonslaRecordingSection.client_section_id == client_section_id,
    ).first()
    if row is None:
        row = HonslaRecordingSection(session_id=session_id, client_section_id=client_section_id, request_sha256=request_sha256)
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
        row = db.query(HonslaRecordingSection).filter(
            HonslaRecordingSection.session_id == session_id,
            HonslaRecordingSection.client_section_id == client_section_id,
        ).one()
    active = db.query(HonslaRecordingSection.id).filter(
        HonslaRecordingSection.session_id == session_id,
        HonslaRecordingSection.id != row.id,
        HonslaRecordingSection.status == "processing",
        HonslaRecordingSection.lease_expires_at > datetime.utcnow(),
    ).first()
    if active is not None:
        raise HonslaOperationConflict("Another Honsla recording is processing; retry shortly.")
    return _claim_row(db, row, content_hash=request_sha256, active_kind="recording")


def checkpoint_transcript(db: DBSession, session_id: int, client_section_id: str, token: str, transcript: str) -> None:
    updated = db.query(HonslaRecordingSection).filter(
        HonslaRecordingSection.session_id == session_id,
        HonslaRecordingSection.client_section_id == client_section_id,
        HonslaRecordingSection.status == "processing",
        HonslaRecordingSection.claim_token == token,
    ).update({HonslaRecordingSection.canonical_transcript: transcript[:100_000], HonslaRecordingSection.updated_at: datetime.utcnow()}, synchronize_session=False)
    if updated != 1:
        db.rollback()
        raise HonslaOperationConflict("Honsla recording ownership was lost.")
    db.commit()


def checkpoint_analysis(
    db: DBSession,
    session_id: int,
    client_section_id: str,
    token: str,
    *,
    local_metrics: dict[str, Any] | None = None,
    pronunciation: dict[str, Any] | None = None,
) -> None:
    values: dict[Any, Any] = {HonslaRecordingSection.updated_at: datetime.utcnow()}
    if local_metrics is not None:
        values[HonslaRecordingSection.local_metrics] = dict(local_metrics)
    if pronunciation is not None:
        values[HonslaRecordingSection.pronunciation_evidence] = dict(pronunciation)
    updated = db.query(HonslaRecordingSection).filter(
        HonslaRecordingSection.session_id == session_id,
        HonslaRecordingSection.client_section_id == client_section_id,
        HonslaRecordingSection.status == "processing",
        HonslaRecordingSection.claim_token == token,
    ).update(values, synchronize_session=False)
    if updated != 1:
        db.rollback()
        raise HonslaOperationConflict("Honsla recording ownership was lost.")
    db.commit()


def complete_section(db: DBSession, *, session_id: int, client_section_id: str, token: str, local_metrics: dict[str, Any], pronunciation_evidence: dict[str, Any], provider_status: dict[str, Any], response: dict[str, Any]) -> dict[str, Any]:
    try:
        row = db.query(HonslaRecordingSection).filter(
            HonslaRecordingSection.session_id == session_id,
            HonslaRecordingSection.client_section_id == client_section_id,
            HonslaRecordingSection.status == "processing",
            HonslaRecordingSection.claim_token == token,
        ).one_or_none()
        session, _state = get_session_state(db, session_id)
        if row is None or session.status != "active":
            raise HonslaOperationConflict("Honsla recording ownership was lost.")
        row.local_metrics = dict(local_metrics or {})
        row.pronunciation_evidence = dict(pronunciation_evidence or {})
        row.provider_status = dict(provider_status or {})
        row.status = "completed"
        row.claim_token = None
        row.lease_expires_at = None
        payload = {**response, "client_section_id": client_section_id, "replayed": False}
        row.replay_response = payload
        rows = completed_sections(db, session_id)
        session.transcript = transcript_entries(rows)
        db.commit()
        return payload
    except Exception:
        db.rollback()
        raise


def release_section(db: DBSession, session_id: int, client_section_id: str, token: str, reason: str) -> None:
    db.query(HonslaRecordingSection).filter(
        HonslaRecordingSection.session_id == session_id,
        HonslaRecordingSection.client_section_id == client_section_id,
        HonslaRecordingSection.claim_token == token,
    ).update({HonslaRecordingSection.status: "pending", HonslaRecordingSection.claim_token: None, HonslaRecordingSection.lease_expires_at: None, HonslaRecordingSection.safe_error: reason[:200]}, synchronize_session=False)
    db.commit()


def completed_sections(db: DBSession, session_id: int) -> list[HonslaRecordingSection]:
    return db.query(HonslaRecordingSection).filter(HonslaRecordingSection.session_id == session_id, HonslaRecordingSection.status == "completed").order_by(HonslaRecordingSection.id.asc()).all()


def transcript_entries(rows: list[HonslaRecordingSection]) -> list[dict[str, Any]]:
    return [{"role": "user", "text": row.canonical_transcript, "timestamp": row.updated_at.isoformat() if row.updated_at else datetime.utcnow().isoformat(), "client_section_id": row.client_section_id} for row in rows if str(row.canonical_transcript or "").strip()]


def evidence(db: DBSession, session_id: int) -> tuple[list[HonslaRecordingSection], list[dict[str, Any]], dict[str, Any]]:
    rows = completed_sections(db, session_id)
    return rows, transcript_entries(rows), aggregate_speech_metrics([dict(row.local_metrics or {}) for row in rows]).to_dict()


def save_generated_script(db: DBSession, session_id: int, script: str) -> None:
    _session, state = get_session_state(db, session_id)
    state.generated_script = script[:100_000]
    db.commit()


def claim_script_generation(db: DBSession, session_id: int, client_operation_id: str, brief_sha256: str) -> Claim:
    _session, state = get_session_state(db, session_id)
    if state.practice_path != "generate_script":
        raise HonslaOperationConflict("This rehearsal does not use generated scripts.")
    row = db.query(HonslaScriptOperation).filter(
        HonslaScriptOperation.session_id == session_id,
        HonslaScriptOperation.client_operation_id == client_operation_id,
    ).first()
    if row is None:
        row = HonslaScriptOperation(
            session_id=session_id,
            client_operation_id=client_operation_id,
            brief_sha256=brief_sha256,
        )
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
        row = db.query(HonslaScriptOperation).filter(
            HonslaScriptOperation.session_id == session_id,
            HonslaScriptOperation.client_operation_id == client_operation_id,
        ).one()
    return _claim_row(db, row, content_hash=brief_sha256, active_kind="script generation")


def checkpoint_script_generation(
    db: DBSession,
    session_id: int,
    client_operation_id: str,
    token: str,
    response: dict[str, Any],
) -> None:
    updated = db.query(HonslaScriptOperation).filter(
        HonslaScriptOperation.session_id == session_id,
        HonslaScriptOperation.client_operation_id == client_operation_id,
        HonslaScriptOperation.status == "processing",
        HonslaScriptOperation.claim_token == token,
    ).update({HonslaScriptOperation.replay_response: dict(response), HonslaScriptOperation.updated_at: datetime.utcnow()}, synchronize_session=False)
    if updated != 1:
        db.rollback()
        raise HonslaOperationConflict("Honsla script generation ownership was lost.")
    db.commit()


def complete_script_generation(db: DBSession, *, session_id: int, client_operation_id: str, token: str, response: dict[str, Any]) -> dict[str, Any]:
    row = db.query(HonslaScriptOperation).filter(
        HonslaScriptOperation.session_id == session_id,
        HonslaScriptOperation.client_operation_id == client_operation_id,
        HonslaScriptOperation.status == "processing",
        HonslaScriptOperation.claim_token == token,
    ).one_or_none()
    if row is None:
        raise HonslaOperationConflict("Honsla script generation ownership was lost.")
    row.status = "completed"
    row.claim_token = None
    row.lease_expires_at = None
    row.provider_status = {"status": "completed", "provider": response.get("provider", "unknown")}
    row.replay_response = dict(response)
    db.commit()
    return dict(response)


def release_script_generation(db: DBSession, session_id: int, client_operation_id: str, token: str, reason: str) -> None:
    db.query(HonslaScriptOperation).filter(
        HonslaScriptOperation.session_id == session_id,
        HonslaScriptOperation.client_operation_id == client_operation_id,
        HonslaScriptOperation.claim_token == token,
    ).update({HonslaScriptOperation.status: "pending", HonslaScriptOperation.claim_token: None, HonslaScriptOperation.lease_expires_at: None, HonslaScriptOperation.safe_error: reason[:200]}, synchronize_session=False)
    db.commit()


def claim_finalization(db: DBSession, session_id: int) -> Claim:
    session, state = get_session_state(db, session_id)
    if state.final_report:
        return Claim(replay_response=dict(state.final_report))
    if session.status != "active":
        raise HonslaOperationConflict("Honsla rehearsal cannot be finalized.")
    if state.practice_path == "generate_script" and state.rehearsal_phase != "practice_workspace":
        raise HonslaOperationConflict("Enter the rehearsal workspace and record a take before requesting a report.")
    now = datetime.utcnow()
    if state.operation_kind == "finalize" and state.operation_expires_at and state.operation_expires_at > now:
        raise HonslaOperationConflict("Honsla report is already processing; retry shortly.")
    token = uuid.uuid4().hex
    state.operation_kind = "finalize"
    state.operation_token = token
    state.operation_expires_at = now + timedelta(seconds=OPERATION_LEASE_SECONDS)
    state.finalization_status = "processing"
    db.commit()
    return Claim(claim_token=token, checkpoint=dict(state.finalization_payload or {}) or None)


def checkpoint_finalization(db: DBSession, session_id: int, token: str, report: dict[str, Any]) -> None:
    updated = db.query(HonslaSessionState).filter(
        HonslaSessionState.session_id == session_id,
        HonslaSessionState.operation_kind == "finalize",
        HonslaSessionState.operation_token == token,
    ).update({HonslaSessionState.finalization_payload: dict(report), HonslaSessionState.updated_at: datetime.utcnow()}, synchronize_session=False)
    if updated != 1:
        db.rollback()
        raise HonslaOperationConflict("Honsla report ownership was lost.")
    db.commit()


def release_finalization(db: DBSession, session_id: int, token: str) -> None:
    db.query(HonslaSessionState).filter(
        HonslaSessionState.session_id == session_id,
        HonslaSessionState.operation_kind == "finalize",
        HonslaSessionState.operation_token == token,
    ).update({HonslaSessionState.operation_kind: None, HonslaSessionState.operation_token: None, HonslaSessionState.operation_expires_at: None, HonslaSessionState.finalization_status: "failed"}, synchronize_session=False)
    db.commit()


def save_report(db: DBSession, session_id: int, report: dict[str, Any], *, claim_token: str | None = None) -> dict[str, Any]:
    session, state = get_session_state(db, session_id)
    if state.final_report:
        return dict(state.final_report)
    if claim_token and (state.operation_kind != "finalize" or state.operation_token != claim_token):
        raise HonslaOperationConflict("Honsla report ownership was lost.")
    state.final_report = dict(report)
    state.finalization_status = "completed"
    state.finalization_payload = None
    state.operation_kind = None
    state.operation_token = None
    state.operation_expires_at = None
    session.status = "completed"
    session.progress_eligible = True
    session.end_time = datetime.utcnow()
    session.duration_seconds = int(round(float(report.get("metrics", {}).get("duration_seconds") or 0)))
    db.commit()
    return dict(report)


def state_payload(db: DBSession, session_id: int) -> dict[str, Any]:
    session, state = get_session_state(db, session_id)
    rows, transcript, metrics = evidence(db, session_id)
    return {
        "session_id": session.id,
        "status": session.status,
        "stage_format": state.stage_format,
        "selected_language": state.selected_language,
        "practice_path": state.practice_path,
        "rehearsal_phase": state.rehearsal_phase or "practice_workspace",
        "own_script": state.own_script or "",
        "event_brief": dict(state.event_brief or {}),
        "generated_script": state.generated_script or "",
        "sections": [{"client_section_id": row.client_section_id, "status": row.status, "transcript": row.canonical_transcript or "", "metrics": dict(row.local_metrics or {}), "pronunciation_evidence": dict(row.pronunciation_evidence or {}), "provider_status": dict(row.provider_status or {})} for row in rows],
        "transcript": transcript,
        "metrics": metrics,
        "report": dict(state.final_report or {}) or None,
        "retention_expires_at": state.retention_expires_at.isoformat() if state.retention_expires_at else None,
    }
