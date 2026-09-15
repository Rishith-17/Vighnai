"""Backend-neutral, owner-scoped persistence for Honsla rehearsals."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Mapping, Protocol, Sequence

from fastapi import Request
from sqlalchemy.orm import Session as DBSession

from app.auth import UserContext
from app.config import settings
from app.dynamodb_codec import ItemTooLarge, serialize_item
from app.dynamodb_repository import (
    DynamoDBRepository,
    FinalizationConflict,
    OperationConflict,
    ProgressProjection,
    SessionConflict,
    StateConflict,
)
from app.honsla_store import (
    Claim as SQLClaim,
    HonslaOperationConflict,
    checkpoint_analysis as sql_checkpoint_analysis,
    checkpoint_finalization as sql_checkpoint_finalization,
    checkpoint_script_generation as sql_checkpoint_script_generation,
    checkpoint_transcript as sql_checkpoint_transcript,
    claim_finalization as sql_claim_finalization,
    claim_script_generation as sql_claim_script_generation,
    claim_section as sql_claim_section,
    complete_script_generation as sql_complete_script_generation,
    complete_section as sql_complete_section,
    create_session as sql_create_session,
    enter_practice_workspace as sql_enter_practice,
    evidence as sql_evidence,
    get_session_state as sql_get_session_state,
    release_finalization as sql_release_finalization,
    release_script_generation as sql_release_script_generation,
    release_section as sql_release_section,
    return_to_script_review as sql_return_to_review,
    save_generated_script as sql_save_generated_script,
    save_report as sql_save_report,
    set_event_brief as sql_set_event_brief,
    set_script as sql_set_script,
    state_payload as sql_state_payload,
)
from app.speech_analysis import aggregate_speech_metrics

HonslaId = str | int
MODE = "honsla_rehearsal"
SCRIPT_SAVE_KIND = "honsla.script.save.v1"
SCRIPT_GENERATE_KIND = "honsla.script.generate.v1"
PHASE_KIND = "honsla.phase.v1"
SECTION_KIND = "honsla.section.v1"
FINALIZE_KIND = "honsla.finalize.v1"
FINALIZE_ID = "honsla:finalize:v1"
LEASE_SECONDS = 300
CLAIM_WAIT_SECONDS = 10.0
CLAIM_POLL_SECONDS = 0.05
MAX_SECTION_PAGES = 10
MAX_TRANSCRIPT_BYTES = 20_000
MAX_BRIEF_BYTES = 12_000
MAX_REPLAY_TEXT_BYTES = 3_000


class HonslaPersistenceError(ValueError):
    """A Honsla resource or durable transition is unavailable."""


@dataclass(frozen=True, slots=True)
class HonslaSnapshot:
    session_id: HonslaId
    status: str
    version: int
    stage_format: str
    selected_language: str
    practice_path: str
    rehearsal_phase: str
    own_script: str
    event_brief: dict[str, Any]
    generated_script: str
    sections: list[dict[str, Any]]
    transcript: list[dict[str, Any]]
    metrics: dict[str, Any]
    report: dict[str, Any] | None
    retention_expires_at: str | None = None
    retention_expires_epoch: int | None = None

    def public_state(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "status": self.status,
            "stage_format": self.stage_format,
            "selected_language": self.selected_language,
            "practice_path": self.practice_path,
            "rehearsal_phase": self.rehearsal_phase,
            "own_script": self.own_script,
            "event_brief": self.event_brief,
            "generated_script": self.generated_script,
            "sections": self.sections,
            "transcript": self.transcript,
            "metrics": self.metrics,
            "report": self.report,
            "retention_expires_at": self.retention_expires_at,
            "max_script_bytes": settings.honsla_max_script_bytes,
        }


@dataclass(frozen=True, slots=True)
class HonslaClaim:
    operation_id: str
    operation_kind: str
    request_hash: str
    base_state_version: int = 0
    state: dict[str, Any] | None = None
    claim_token: str | None = None
    replay_response: dict[str, Any] | None = None
    checkpoint: dict[str, Any] | None = None

    @property
    def is_replay(self) -> bool:
        return self.replay_response is not None


class HonslaPersistence(Protocol):
    def create(self, *, stage_format: str, selected_language: str, practice_path: str) -> HonslaId: ...
    def load(self, session_id: HonslaId) -> HonslaSnapshot: ...
    def save_script(self, session_id: HonslaId, script: str, operation_id: str) -> dict[str, Any]: ...
    def transition_phase(self, session_id: HonslaId, target: str, operation_id: str) -> dict[str, Any]: ...
    def claim_script_generation(self, session_id: HonslaId, operation_id: str, request_hash: str) -> HonslaClaim: ...
    def checkpoint_script_generation(self, session_id: HonslaId, claim: HonslaClaim, brief: Mapping[str, Any], result: Mapping[str, Any]) -> None: ...
    def complete_script_generation(self, session_id: HonslaId, claim: HonslaClaim, brief: Mapping[str, Any], result: Mapping[str, Any]) -> dict[str, Any]: ...
    def release_script_generation(self, session_id: HonslaId, claim: HonslaClaim) -> None: ...
    def claim_section(self, session_id: HonslaId, section_id: str, request_hash: str) -> HonslaClaim: ...
    def checkpoint_transcript(self, session_id: HonslaId, claim: HonslaClaim, transcript: str) -> None: ...
    def checkpoint_analysis(self, session_id: HonslaId, claim: HonslaClaim, *, local_metrics: Mapping[str, Any] | None = None, pronunciation: Mapping[str, Any] | None = None) -> None: ...
    def complete_section(self, session_id: HonslaId, claim: HonslaClaim, response: Mapping[str, Any]) -> dict[str, Any]: ...
    def release_section(self, session_id: HonslaId, claim: HonslaClaim) -> None: ...
    def durable_evidence(self, session_id: HonslaId) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]: ...
    def claim_finalization(self, session_id: HonslaId) -> HonslaClaim: ...
    def checkpoint_finalization(self, session_id: HonslaId, claim: HonslaClaim, report: Mapping[str, Any]) -> None: ...
    def finalize(self, session_id: HonslaId, claim: HonslaClaim, report: Mapping[str, Any]) -> dict[str, Any]: ...
    def release_finalization(self, session_id: HonslaId, claim: HonslaClaim) -> None: ...
    def abandon(self, session_id: HonslaId) -> dict[str, Any]: ...
    @contextmanager
    def heartbeat(self, session_id: HonslaId, claim: HonslaClaim): ...


def utf8_size(value: str) -> int:
    return len(str(value or "").encode("utf-8"))


def require_script_size(value: str) -> str:
    normalized = "\n".join(line.rstrip() for line in str(value or "").strip().splitlines()).strip()
    if not normalized:
        raise HonslaPersistenceError("A non-empty script is required.")
    if utf8_size(normalized) > settings.honsla_max_script_bytes:
        raise HonslaPersistenceError(
            f"Script exceeds the configured {settings.honsla_max_script_bytes}-byte UTF-8 limit."
        )
    return normalized


def require_brief_size(value: Mapping[str, Any]) -> dict[str, Any]:
    result = dict(value)
    if len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > MAX_BRIEF_BYTES:
        raise HonslaPersistenceError("Event brief exceeds the supported UTF-8 size limit.")
    return result


def _bounded_utf8(value: Any, maximum: int) -> str:
    raw = str(value or "").encode("utf-8")
    if len(raw) <= maximum:
        return str(value or "")
    return raw[:maximum].decode("utf-8", errors="ignore")


def _compact_metrics(value: Mapping[str, Any] | None) -> dict[str, Any]:
    source = dict(value or {})
    scalar = (
        "duration_seconds", "word_count", "words_per_minute", "pace_verdict",
        "filler_count", "filler_rate_per_min", "hedging_count", "stumble_count",
        "long_pause_count", "total_pause_seconds", "speaking_ratio",
    )
    result = {key: source[key] for key in scalar if isinstance(source.get(key), (str, int, float, bool))}
    result["filler_words_found"] = [str(item)[:100] for item in list(source.get("filler_words_found") or [])[:20]]
    result["likely_mispronounced"] = [str(item)[:100] for item in list(source.get("likely_mispronounced") or [])[:12]]
    return result


def _compact_pronunciation(value: Mapping[str, Any] | None, *, replay: bool = False) -> dict[str, Any]:
    source = dict(value or {})
    allowed = (
        "eligibility", "status", "source", "reason", "provider", "locale", "Accuracy",
        "Fluency", "Prosody", "PronScore", "accuracy_score", "fluency_score",
        "prosody_score", "pronunciation_score", "assessed_word_count",
        "assessed_phoneme_count", "assessed_duration_seconds",
    )
    result = {key: source[key] for key in allowed if key in source and isinstance(source.get(key), (str, int, float, bool, type(None)))}
    result["azure_recognition_text"] = _bounded_utf8(source.get("azure_recognition_text"), 512 if replay else 4_000)
    difficult: list[dict[str, Any]] = []
    for item in list(source.get("difficult_words") or [])[: (8 if replay else 40)]:
        if isinstance(item, Mapping):
            compact = {key: str(item[key])[:100] for key in ("word", "error_type", "phoneme", "suggestion") if key in item}
            for key in ("accuracy_score", "score"):
                if isinstance(item.get(key), (int, float)):
                    compact[key] = item[key]
            if compact:
                difficult.append(compact)
    result["difficult_words"] = difficult
    return result


def _bound_hash(kind: str, value: str) -> str:
    return hashlib.sha256(f"{kind}:{value}".encode("utf-8")).hexdigest()


def _operation_id(kind: str, client_id: str) -> str:
    return f"{kind.split('.')[1]}:{client_id}"


def _retention() -> tuple[str, int]:
    expiry = datetime.now(UTC) + timedelta(days=settings.honsla_retention_days)
    return expiry.isoformat().replace("+00:00", "Z"), int(expiry.timestamp())


class SQLHonslaPersistence:
    """Development compatibility adapter around the legacy SQLite store."""

    def __init__(self, db: DBSession) -> None:
        self.db = db

    @staticmethod
    def _sid(session_id: HonslaId) -> int:
        try:
            sid = int(session_id)
        except (TypeError, ValueError) as exc:
            raise HonslaPersistenceError("Honsla rehearsal session not found.") from exc
        if sid <= 0:
            raise HonslaPersistenceError("Honsla rehearsal session not found.")
        return sid

    @staticmethod
    def _claim(operation_id: str, kind: str, request_hash: str, value: SQLClaim) -> HonslaClaim:
        return HonslaClaim(operation_id, kind, request_hash, claim_token=value.claim_token, replay_response=value.replay_response, checkpoint=value.checkpoint)

    def create(self, *, stage_format: str, selected_language: str, practice_path: str) -> int:
        session, _state = sql_create_session(self.db, stage_format=stage_format, selected_language=selected_language, practice_path=practice_path)
        return int(session.id)

    def load(self, session_id: HonslaId) -> HonslaSnapshot:
        payload = sql_state_payload(self.db, self._sid(session_id))
        return HonslaSnapshot(
            payload["session_id"], payload["status"], 0, payload["stage_format"],
            payload["selected_language"], payload["practice_path"], payload["rehearsal_phase"],
            payload["own_script"], dict(payload["event_brief"]), payload["generated_script"],
            list(payload["sections"]), list(payload["transcript"]), dict(payload["metrics"]),
            dict(payload["report"]) if payload.get("report") else None, payload.get("retention_expires_at"),
        )

    def save_script(self, session_id: HonslaId, script: str, operation_id: str) -> dict[str, Any]:
        try:
            return sql_set_script(self.db, self._sid(session_id), require_script_size(script))
        except HonslaOperationConflict as exc:
            raise HonslaPersistenceError(str(exc)) from exc

    def transition_phase(self, session_id: HonslaId, target: str, operation_id: str) -> dict[str, Any]:
        try:
            if target == "practice_workspace":
                sql_enter_practice(self.db, self._sid(session_id))
            else:
                sql_return_to_review(self.db, self._sid(session_id))
            return self.load(session_id).public_state()
        except HonslaOperationConflict as exc:
            raise HonslaPersistenceError(str(exc)) from exc

    def claim_script_generation(self, session_id: HonslaId, operation_id: str, request_hash: str) -> HonslaClaim:
        try:
            return self._claim(operation_id, SCRIPT_GENERATE_KIND, request_hash, sql_claim_script_generation(self.db, self._sid(session_id), operation_id, request_hash))
        except HonslaOperationConflict as exc:
            raise HonslaPersistenceError(str(exc)) from exc

    def checkpoint_script_generation(self, session_id: HonslaId, claim: HonslaClaim, brief: Mapping[str, Any], result: Mapping[str, Any]) -> None:
        sql_checkpoint_script_generation(self.db, self._sid(session_id), claim.operation_id, str(claim.claim_token), {"generated": dict(result)})

    def complete_script_generation(self, session_id: HonslaId, claim: HonslaClaim, brief: Mapping[str, Any], result: Mapping[str, Any]) -> dict[str, Any]:
        sid = self._sid(session_id)
        sql_set_event_brief(self.db, sid, dict(brief))
        sql_save_generated_script(self.db, sid, require_script_size(str(result.get("script") or result.get("generated_script") or "")))
        response = dict(result)
        response["generated_script"] = response.pop("script", response.get("generated_script", ""))
        response["replayed"] = False
        return sql_complete_script_generation(self.db, session_id=sid, client_operation_id=claim.operation_id, token=str(claim.claim_token), response=response)

    def release_script_generation(self, session_id: HonslaId, claim: HonslaClaim) -> None:
        sql_release_script_generation(self.db, self._sid(session_id), claim.operation_id, str(claim.claim_token), "text_provider_error")

    def claim_section(self, session_id: HonslaId, section_id: str, request_hash: str) -> HonslaClaim:
        try:
            return self._claim(section_id, SECTION_KIND, request_hash, sql_claim_section(self.db, self._sid(session_id), section_id, request_hash))
        except HonslaOperationConflict as exc:
            raise HonslaPersistenceError(str(exc)) from exc

    def checkpoint_transcript(self, session_id: HonslaId, claim: HonslaClaim, transcript: str) -> None:
        sql_checkpoint_transcript(self.db, self._sid(session_id), claim.operation_id, str(claim.claim_token), transcript)

    def checkpoint_analysis(self, session_id: HonslaId, claim: HonslaClaim, *, local_metrics: Mapping[str, Any] | None = None, pronunciation: Mapping[str, Any] | None = None) -> None:
        sql_checkpoint_analysis(self.db, self._sid(session_id), claim.operation_id, str(claim.claim_token), local_metrics=local_metrics, pronunciation=pronunciation)

    def complete_section(self, session_id: HonslaId, claim: HonslaClaim, response: Mapping[str, Any]) -> dict[str, Any]:
        checkpoint = dict(claim.checkpoint or {})
        return sql_complete_section(
            self.db, session_id=self._sid(session_id), client_section_id=claim.operation_id,
            token=str(claim.claim_token), local_metrics=dict(checkpoint.get("local_metrics") or response.get("metrics") or {}),
            pronunciation_evidence=dict(checkpoint.get("pronunciation") or response.get("pronunciation_evidence") or {}),
            provider_status={"status": "completed", "provider": "sarvam_stt"}, response=dict(response),
        )

    def release_section(self, session_id: HonslaId, claim: HonslaClaim) -> None:
        sql_release_section(self.db, self._sid(session_id), claim.operation_id, str(claim.claim_token), "speech_provider_error")

    def durable_evidence(self, session_id: HonslaId) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        rows, transcript, metrics = sql_evidence(self.db, self._sid(session_id))
        sections = [{"pronunciation_evidence": dict(row.pronunciation_evidence or {})} for row in rows]
        return sections, transcript, metrics

    def claim_finalization(self, session_id: HonslaId) -> HonslaClaim:
        try:
            value = sql_claim_finalization(self.db, self._sid(session_id))
            return self._claim(FINALIZE_ID, FINALIZE_KIND, _bound_hash(FINALIZE_KIND, str(session_id)), value)
        except HonslaOperationConflict as exc:
            raise HonslaPersistenceError(str(exc)) from exc

    def checkpoint_finalization(self, session_id: HonslaId, claim: HonslaClaim, report: Mapping[str, Any]) -> None:
        sql_checkpoint_finalization(self.db, self._sid(session_id), str(claim.claim_token), dict(report))

    def finalize(self, session_id: HonslaId, claim: HonslaClaim, report: Mapping[str, Any]) -> dict[str, Any]:
        return sql_save_report(self.db, self._sid(session_id), dict(report), claim_token=str(claim.claim_token))

    def release_finalization(self, session_id: HonslaId, claim: HonslaClaim) -> None:
        sql_release_finalization(self.db, self._sid(session_id), str(claim.claim_token))

    def abandon(self, session_id: HonslaId) -> dict[str, Any]:
        session, _state = sql_get_session_state(self.db, self._sid(session_id))
        if session.status == "completed":
            raise HonslaPersistenceError("A completed Honsla rehearsal cannot be abandoned.")
        session.status = "abandoned"
        self.db.commit()
        return {"session_id": session.id, "status": "abandoned", "report": None}

    @contextmanager
    def heartbeat(self, session_id: HonslaId, claim: HonslaClaim):
        yield


class DynamoDBHonslaPersistence:
    """Owner-scoped, restart-safe Honsla adapter over shared DynamoDB primitives."""

    def __init__(self, repository: DynamoDBRepository, user: UserContext) -> None:
        self.repository = repository
        self.user = user

    @staticmethod
    def _translate(exc: Exception) -> HonslaPersistenceError:
        replacements = {
            "Session does not exist in this owner partition.": "Honsla rehearsal session not found.",
            "Session mode does not match expected mode.": "Honsla rehearsal session not found.",
            "Session is not active.": "Honsla rehearsal is not active.",
            "Operation ID was already used for a different request.": "This client operation ID was already used with different content.",
            "Another session operation is still processing.": "Another Honsla operation is processing; retry shortly.",
            "Operation is already in progress.": "Another Honsla operation is processing; retry shortly.",
        }
        return HonslaPersistenceError(replacements.get(str(exc), str(exc)))

    def create(self, *, stage_format: str, selected_language: str, practice_path: str) -> str:
        self.repository.ensure_profile(self.user)
        expires_at, expires_epoch = _retention()
        created = self.repository.create_session(
            self.user,
            mode=MODE,
            title=stage_format[:200],
            metadata={"difficulty_level": 3, "retention_expires_at": expires_at, "retention_expires_epoch": expires_epoch},
            initial_state={
                "schema_version": 1,
                "stage_format": stage_format,
                "selected_language": selected_language,
                "practice_path": practice_path,
                "rehearsal_phase": "script_review" if practice_path == "generate_script" else "practice_workspace",
                "own_script": "",
                "event_brief": {},
                "generated_script": "",
                "script_version": 0,
                "completed_sections": 0,
                "finalization_status": "idle",
                "retention_expires_at": expires_at,
                "retention_expires_epoch": expires_epoch,
            },
        )
        return created.session_id

    def _sections(self, session_id: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        cursor: str | None = None
        for _page in range(MAX_SECTION_PAGES):
            page = self.repository.list_session_sections(self.user, session_id, limit=100, cursor=cursor)
            rows.extend(dict(item) for item in page.items)
            cursor = page.cursor
            if cursor is None:
                return rows
        raise HonslaPersistenceError("Honsla rehearsal exceeds the supported recording count.")

    @staticmethod
    def _evidence(rows: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        sections: list[dict[str, Any]] = []
        transcript: list[dict[str, Any]] = []
        metrics_items: list[dict[str, Any]] = []
        for row in rows:
            section = dict(row.get("section") or {})
            section_id = str(section.get("client_section_id") or row.get("operation_id") or "")
            text = str(section.get("transcript") or "")
            public = {
                "client_section_id": section_id,
                "status": "completed",
                "transcript": text,
                "metrics": dict(section.get("local_metrics") or {}),
                "pronunciation_evidence": dict(section.get("pronunciation_evidence") or {}),
                "provider_status": dict(section.get("provider_status") or {}),
            }
            sections.append(public)
            metrics_items.append(public["metrics"])
            if text.strip():
                transcript.append({"role": "user", "text": text, "timestamp": row.get("created_at"), "client_section_id": section_id})
        return sections, transcript, aggregate_speech_metrics(metrics_items).to_dict()

    def load(self, session_id: HonslaId) -> HonslaSnapshot:
        sid = str(session_id)
        meta = self.repository.get_session_meta(self.user, sid, consistent=True)
        state_record = self.repository.get_session_state(self.user, sid, consistent=True)
        if meta is None or state_record is None or meta.get("mode") != MODE:
            raise HonslaPersistenceError("Honsla rehearsal session not found.")
        state = dict(state_record.get("state") or {})
        sections, transcript, metrics = self._evidence(self._sections(sid))
        report_record = self.repository.get_report(self.user, sid, consistent=True)
        report = dict(report_record.get("report") or {}) if report_record else None
        return HonslaSnapshot(
            sid, str(state_record.get("status")), int(state_record.get("version") or 0),
            str(state.get("stage_format") or ""), str(state.get("selected_language") or ""),
            str(state.get("practice_path") or ""), str(state.get("rehearsal_phase") or "practice_workspace"),
            str(state.get("own_script") or ""), dict(state.get("event_brief") or {}),
            str(state.get("generated_script") or ""), sections, transcript, metrics, report,
            state.get("retention_expires_at"), state.get("retention_expires_epoch"),
        )

    def _claim(self, session_id: HonslaId, client_id: str, kind: str, request_hash: str) -> HonslaClaim:
        sid = str(session_id)
        op_id = _operation_id(kind, client_id)
        deadline = time.monotonic() + CLAIM_WAIT_SECONDS
        while True:
            try:
                claimed = self.repository.claim_session_operation(
                    self.user, sid, operation_id=op_id, operation_kind=kind,
                    request_hash=_bound_hash(kind, request_hash), lease_seconds=LEASE_SECONDS,
                    expected_mode=MODE,
                )
                state = dict(claimed.state or {})
                checkpoint = dict(state.get("operation_checkpoint") or {})
                if checkpoint and checkpoint.get("operation_id") != op_id:
                    if claimed.claim_token:
                        self.repository.release_session_operation(self.user, sid, op_id, operation_kind=kind, claim_token=claimed.claim_token)
                    raise HonslaPersistenceError("Retry the previously checkpointed Honsla operation first.")
                return HonslaClaim(
                    op_id, kind, _bound_hash(kind, request_hash), claimed.base_state_version,
                    state, claimed.claim_token, claimed.replay_response, checkpoint or None,
                )
            except OperationConflict as exc:
                if "different request" in str(exc) or time.monotonic() >= deadline:
                    raise self._translate(exc) from exc
                time.sleep(CLAIM_POLL_SECONDS)
            except (SessionConflict, StateConflict) as exc:
                raise self._translate(exc) from exc

    def _complete_state(self, session_id: HonslaId, claim: HonslaClaim, state: Mapping[str, Any], response: Mapping[str, Any]) -> dict[str, Any]:
        try:
            self.repository.complete_session_operation(
                self.user, str(session_id), claim.operation_id,
                request_hash=claim.request_hash, operation_kind=claim.operation_kind,
                claim_token=str(claim.claim_token), expected_state_version=claim.base_state_version,
                state=dict(state), response=dict(response),
            )
        except (OperationConflict, StateConflict, ItemTooLarge) as exc:
            raise self._translate(exc) from exc
        return dict(response)

    def save_script(self, session_id: HonslaId, script: str, operation_id: str) -> dict[str, Any]:
        normalized = require_script_size(script)
        claim = self._claim(session_id, operation_id, SCRIPT_SAVE_KIND, hashlib.sha256(normalized.encode("utf-8")).hexdigest())
        if claim.is_replay:
            snapshot = self.load(session_id)
            source = str((claim.replay_response or {}).get("source") or "own_script")
            script_value = snapshot.generated_script if source == "generated_script" else snapshot.own_script
            return {"script": script_value, "source": source, "replayed": True}
        state = dict(claim.state or {})
        path = state.get("practice_path")
        if path == "own_script":
            state["own_script"], source = normalized, "own_script"
        elif path == "generate_script":
            state["generated_script"], source = normalized, "generated_script"
        else:
            self.release_script_generation(session_id, claim)
            raise HonslaPersistenceError("This rehearsal does not use a saved script.")
        state["script_version"] = int(state.get("script_version") or 0) + 1
        public_response = {"script": normalized, "source": source, "replayed": False}
        self._complete_state(session_id, claim, state, {"source": source, "replayed": False})
        return public_response

    def transition_phase(self, session_id: HonslaId, target: str, operation_id: str) -> dict[str, Any]:
        claim = self._claim(session_id, operation_id, PHASE_KIND, target)
        if claim.is_replay:
            return self.load(session_id).public_state()
        state = dict(claim.state or {})
        if state.get("practice_path") != "generate_script":
            self.release_script_generation(session_id, claim)
            raise HonslaPersistenceError("This rehearsal does not have a generated-script review.")
        if target == "practice_workspace" and not str(state.get("generated_script") or "").strip():
            self.release_script_generation(session_id, claim)
            raise HonslaPersistenceError("Generate or save a script before starting rehearsal.")
        state["rehearsal_phase"] = target
        self._complete_state(session_id, claim, state, {"rehearsal_phase": target})
        return self.load(session_id).public_state()

    def claim_script_generation(self, session_id: HonslaId, operation_id: str, request_hash: str) -> HonslaClaim:
        claim = self._claim(session_id, operation_id, SCRIPT_GENERATE_KIND, request_hash)
        if claim.is_replay:
            snapshot = self.load(session_id)
            object.__setattr__(claim, "replay_response", {**dict(claim.replay_response or {}), "generated_script": snapshot.generated_script})
        elif (claim.state or {}).get("practice_path") != "generate_script":
            self.release_script_generation(session_id, claim)
            raise HonslaPersistenceError("This rehearsal does not use generated scripts.")
        return claim

    def _checkpoint(self, session_id: HonslaId, claim: HonslaClaim, payload: Mapping[str, Any]) -> None:
        state = dict(claim.state or {})
        state["operation_checkpoint"] = {"operation_id": claim.operation_id, "operation_kind": claim.operation_kind, **dict(payload)}
        try:
            self.repository.checkpoint_session_operation(
                self.user, str(session_id), operation_kind=claim.operation_kind,
                claim_token=str(claim.claim_token), expected_state_version=claim.base_state_version,
                state=state,
            )
        except (OperationConflict, StateConflict, ItemTooLarge) as exc:
            raise self._translate(exc) from exc

    def checkpoint_script_generation(self, session_id: HonslaId, claim: HonslaClaim, brief: Mapping[str, Any], result: Mapping[str, Any]) -> None:
        self._checkpoint(session_id, claim, {"brief": require_brief_size(brief), "generated": dict(result)})

    def complete_script_generation(self, session_id: HonslaId, claim: HonslaClaim, brief: Mapping[str, Any], result: Mapping[str, Any]) -> dict[str, Any]:
        script = require_script_size(str(result.get("script") or result.get("generated_script") or ""))
        state = dict(claim.state or {})
        state.pop("operation_checkpoint", None)
        state["event_brief"] = require_brief_size(brief)
        state["generated_script"] = script
        state["script_version"] = int(state.get("script_version") or 0) + 1
        public_response = {**dict(result), "generated_script": script, "replayed": False}
        public_response.pop("script", None)
        replay_response = {key: value for key, value in public_response.items() if key != "generated_script"}
        self._complete_state(session_id, claim, state, replay_response)
        return public_response

    def release_script_generation(self, session_id: HonslaId, claim: HonslaClaim) -> None:
        self._release(session_id, claim)

    def claim_section(self, session_id: HonslaId, section_id: str, request_hash: str) -> HonslaClaim:
        claim = self._claim(session_id, section_id, SECTION_KIND, request_hash)
        state = dict(claim.state or {})
        if not claim.is_replay and state.get("practice_path") == "generate_script" and state.get("rehearsal_phase") != "practice_workspace":
            self._release(session_id, claim)
            raise HonslaPersistenceError("Review your script and enter the rehearsal workspace before recording.")
        return claim

    def _section_checkpoint(self, session_id: HonslaId, claim: HonslaClaim, updates: Mapping[str, Any]) -> None:
        state = dict(claim.state or {})
        checkpoint = dict(state.get("operation_checkpoint") or {})
        checkpoint.update({"operation_id": claim.operation_id, "operation_kind": SECTION_KIND, **dict(updates)})
        state["operation_checkpoint"] = checkpoint
        try:
            self.repository.checkpoint_session_operation(
                self.user, str(session_id), operation_kind=SECTION_KIND,
                claim_token=str(claim.claim_token), expected_state_version=claim.base_state_version,
                state=state,
            )
            object.__setattr__(claim, "checkpoint", checkpoint)
            object.__setattr__(claim, "state", state)
        except (OperationConflict, StateConflict, ItemTooLarge) as exc:
            raise self._translate(exc) from exc

    def checkpoint_transcript(self, session_id: HonslaId, claim: HonslaClaim, transcript: str) -> None:
        if utf8_size(transcript) > MAX_TRANSCRIPT_BYTES:
            raise HonslaPersistenceError(f"Canonical transcript exceeds the supported {MAX_TRANSCRIPT_BYTES}-byte UTF-8 limit.")
        self._section_checkpoint(session_id, claim, {"transcript": transcript})

    def checkpoint_analysis(self, session_id: HonslaId, claim: HonslaClaim, *, local_metrics: Mapping[str, Any] | None = None, pronunciation: Mapping[str, Any] | None = None) -> None:
        updates: dict[str, Any] = {}
        if local_metrics is not None:
            updates["local_metrics"] = _compact_metrics(local_metrics)
        if pronunciation is not None:
            updates["pronunciation"] = _compact_pronunciation(pronunciation)
        self._section_checkpoint(session_id, claim, updates)

    def complete_section(self, session_id: HonslaId, claim: HonslaClaim, response: Mapping[str, Any]) -> dict[str, Any]:
        checkpoint = dict(claim.checkpoint or {})
        transcript = str(checkpoint.get("transcript") or "")
        metrics = _compact_metrics(checkpoint.get("local_metrics") or response.get("metrics") or {})
        pronunciation = _compact_pronunciation(checkpoint.get("pronunciation") or response.get("pronunciation_evidence") or {})
        state = dict(claim.state or {})
        state.pop("operation_checkpoint", None)
        state["completed_sections"] = int(state.get("completed_sections") or 0) + 1
        expires_at = str(state.get("retention_expires_at") or "")
        expires_epoch = int(state.get("retention_expires_epoch") or 0)
        section = {
            "client_section_id": claim.operation_id.split(":", 1)[-1],
            "transcript": transcript,
            "local_metrics": metrics,
            "pronunciation_evidence": pronunciation,
            "provider_status": {"status": "completed", "provider": "sarvam_stt"},
            "script_version": int(state.get("script_version") or 0),
            "retention_expires_at": expires_at,
            "retention_expires_epoch": expires_epoch,
        }
        public = dict(response)
        public["user_text"] = _bounded_utf8(public.get("user_text"), MAX_REPLAY_TEXT_BYTES)
        public["metrics"] = metrics
        public["pronunciation_evidence"] = _compact_pronunciation(pronunciation, replay=True)
        public["client_section_id"] = section["client_section_id"]
        public["replayed"] = False
        try:
            serialize_item({"pk": "x", "sk": "x", "entity_type": "operation", "response": public})
            self.repository.complete_session_section(
                self.user, str(session_id), claim.operation_id,
                request_hash=claim.request_hash, operation_kind=SECTION_KIND,
                claim_token=str(claim.claim_token), expected_state_version=claim.base_state_version,
                state=state, section=section, response=public,
            )
        except (OperationConflict, StateConflict, ItemTooLarge) as exc:
            raise self._translate(exc) from exc
        return public

    def release_section(self, session_id: HonslaId, claim: HonslaClaim) -> None:
        self._release(session_id, claim)

    def durable_evidence(self, session_id: HonslaId) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
        return self._evidence(self._sections(str(session_id)))

    def claim_finalization(self, session_id: HonslaId) -> HonslaClaim:
        snapshot = self.load(session_id)
        if snapshot.status == "completed" and snapshot.report:
            return HonslaClaim(FINALIZE_ID, FINALIZE_KIND, _bound_hash(FINALIZE_KIND, str(session_id)), replay_response=snapshot.report)
        if snapshot.status != "active":
            raise HonslaPersistenceError("Honsla rehearsal cannot be finalized.")
        claim = self._claim(session_id, "finalize:v1", FINALIZE_KIND, str(session_id))
        if claim.is_replay:
            report = self.load(session_id).report
            if report is None:
                raise HonslaPersistenceError("Honsla finalization is incomplete; retry shortly.")
            return HonslaClaim(claim.operation_id, claim.operation_kind, claim.request_hash, claim.base_state_version, claim.state, replay_response=report)
        return claim

    def checkpoint_finalization(self, session_id: HonslaId, claim: HonslaClaim, report: Mapping[str, Any]) -> None:
        self._checkpoint(session_id, claim, {"final_report": dict(report)})

    @staticmethod
    def _progress_values(current: Mapping[str, Any] | None, score: float) -> dict[str, Any]:
        count = int((current or {}).get("completed_sessions") or 0)
        average = float((current or {}).get("average_score") or 0)
        next_count = count + 1
        return {"completed_sessions": next_count, "average_score": round(((average * count) + score) / next_count, 2), "latest_score": score, "previous_score": (current or {}).get("latest_score")}

    def finalize(self, session_id: HonslaId, claim: HonslaClaim, report: Mapping[str, Any]) -> dict[str, Any]:
        score_values = [float(item.get("value")) for item in dict(report.get("scorecards") or {}).values() if isinstance(item, Mapping) and isinstance(item.get("value"), (int, float))]
        score = round(sum(score_values) / len(score_values), 2) if score_values else 0.0
        canonical = {**dict(report), "overall_score": score, "top_actions": list(report.get("improvement_guidance") or [])[:3]}
        mode_progress = self.repository.get_progress(self.user, scope="mode", mode=MODE, consistent=True)
        overall_progress = self.repository.get_progress(self.user, scope="overall", consistent=True)
        progress = [
            ProgressProjection(scope="mode", mode=MODE, expected_version=int((mode_progress or {}).get("version") or 0), values={**self._progress_values(mode_progress, score), "category_scores": {key: value.get("value") for key, value in dict(canonical.get("scorecards") or {}).items() if isinstance(value, Mapping)}}),
            ProgressProjection(scope="overall", expected_version=int((overall_progress or {}).get("version") or 0), values=self._progress_values(overall_progress, score)),
        ]
        profile = self.repository.ensure_profile(self.user)
        weaknesses = list(profile.get("weaknesses") or [])
        for action in canonical["top_actions"]:
            tagged = f"[{MODE}] {action}"
            if tagged not in weaknesses:
                weaknesses.append(tagged)
        state = dict(claim.state or {})
        state.pop("operation_checkpoint", None)
        state["finalization_status"] = "completed"
        try:
            result = self.repository.finalize_claimed_session(
                self.user, str(session_id), operation_id=claim.operation_id,
                operation_kind=FINALIZE_KIND, claim_token=str(claim.claim_token),
                expected_state_version=claim.base_state_version, state=state, report=canonical,
                progress=progress, profile_values={"weaknesses": weaknesses[-15:]},
            )
        except (FinalizationConflict, OperationConflict, StateConflict, ItemTooLarge) as exc:
            raise self._translate(exc) from exc
        return dict(result.report.get("report") or {})

    def release_finalization(self, session_id: HonslaId, claim: HonslaClaim) -> None:
        self._release(session_id, claim)

    def _release(self, session_id: HonslaId, claim: HonslaClaim) -> None:
        try:
            self.repository.release_session_operation(
                self.user, str(session_id), claim.operation_id,
                operation_kind=claim.operation_kind, claim_token=str(claim.claim_token),
            )
        except OperationConflict:
            pass

    def abandon(self, session_id: HonslaId) -> dict[str, Any]:
        """Abandon idempotently; the durable lifecycle transition is its own key."""
        snapshot = self.load(session_id)
        try:
            self.repository.abandon_session(
                self.user, str(session_id),
                expected_state_version=snapshot.version, expected_mode=MODE,
            )
        except (OperationConflict, SessionConflict, StateConflict) as exc:
            raise self._translate(exc) from exc
        return {"session_id": str(session_id), "status": "abandoned", "report": None}

    @contextmanager
    def heartbeat(self, session_id: HonslaId, claim: HonslaClaim):
        try:
            self.repository.renew_session_operation(
                self.user, str(session_id), claim.operation_id,
                operation_kind=claim.operation_kind, claim_token=str(claim.claim_token),
                lease_seconds=LEASE_SECONDS,
            )
        except OperationConflict as exc:
            raise self._translate(exc) from exc
        interval = max(0.05, min(5.0, LEASE_SECONDS / 3.0))
        stopped = threading.Event()
        lost = threading.Event()

        def renew() -> None:
            while not stopped.wait(interval):
                try:
                    self.repository.renew_session_operation(
                        self.user, str(session_id), claim.operation_id,
                        operation_kind=claim.operation_kind, claim_token=str(claim.claim_token),
                        lease_seconds=LEASE_SECONDS,
                    )
                except Exception:
                    lost.set()
                    return

        worker = threading.Thread(target=renew, daemon=True, name="honsla-dynamodb-lease")
        worker.start()
        try:
            yield
            if lost.is_set():
                raise HonslaPersistenceError("Honsla operation ownership was lost.")
        finally:
            stopped.set()
            worker.join(timeout=max(1.0, interval * 2))


def get_honsla_persistence(request: Request):
    """Resolve verified owner persistence without opening SQLite in DynamoDB mode."""
    from fastapi import HTTPException

    from app.dynamodb_dependencies import get_current_user

    user = get_current_user(request)
    backend = settings.persistence_backend.strip().lower()
    if backend == "dynamodb":
        repository = getattr(request.app.state, "dynamodb_repository", None)
        if not isinstance(repository, DynamoDBRepository):
            raise HTTPException(status_code=503, detail="Persistence service unavailable.")
        yield DynamoDBHonslaPersistence(repository, user)
        return
    if backend == "sqlite" and settings.is_development:
        from app.database import SessionLocal, require_local_sqlite

        require_local_sqlite()
        db = SessionLocal()
        try:
            yield SQLHonslaPersistence(db)
        finally:
            db.close()
        return
    raise HTTPException(status_code=503, detail="Persistence service unavailable.")
