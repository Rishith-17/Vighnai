"""Owner-scoped persistence boundary for Fundamentals/Aadhar."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Mapping, Protocol, Sequence

from fastapi import Request
from sqlalchemy import func
from sqlalchemy.orm import Session as DBSession

from app.aadhar_store import (
    AadharOperationConflict,
    checkpoint_analysis as sql_checkpoint_analysis,
    checkpoint_finalization as sql_checkpoint_finalization,
    checkpoint_transcript as sql_checkpoint_transcript,
    claim_finalization as sql_claim_finalization,
    claim_section as sql_claim_section,
    complete_section as sql_complete_section,
    create_session_with_state,
    durable_evidence as sql_durable_evidence,
    finalize_session as sql_finalize_session,
    release_finalization as sql_release_finalization,
    release_section as sql_release_section,
)
from app.auth import UserContext
from app.azure_pronunciation import aggregate_pronunciation
from app.dynamodb_codec import ItemTooLarge, serialize_item
from app.dynamodb_repository import (
    DynamoDBRepository,
    FinalizationConflict,
    OperationConflict,
    ProgressProjection,
    SessionConflict,
    StateConflict,
    VocabularyConflict,
)
from app.models import Session, Vocabulary
from app.repositories import (
    MIN_PARTICIPANT_SPEAKING_SECONDS,
    MIN_PARTICIPANT_WORDS,
    VocabularyRepository,
    has_meaningful_participant_evidence,
    has_sufficient_participant_substance,
)
from app.speech_analysis import aggregate_speech_metrics

AadharId = str | int
MODE = "fundamentals"
SECTION_OPERATION_KIND = "aadhar.section.v1"
FINALIZE_OPERATION_KIND = "aadhar.finalize.v1"
FINALIZE_OPERATION_ID = "aadhar:finalize:v1"
SECTION_LEASE_SECONDS = 300
FINALIZATION_LEASE_SECONDS = 300
CLAIM_WAIT_SECONDS = 10.0
CLAIM_POLL_SECONDS = 0.05
MAX_SECTION_PAGES = 10
MAX_TRANSCRIPT_CHARS = 24_000


class AadharPersistenceError(ValueError):
    """A Fundamentals resource or durable transition is unavailable."""


@dataclass(frozen=True, slots=True)
class AadharSnapshot:
    session_id: AadharId
    status: str
    version: int
    topic: str
    transcript: list[dict[str, Any]]
    metrics: dict[str, Any]
    pronunciation: dict[str, Any]
    report: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class AadharSectionClaim:
    operation_id: str
    request_hash: str
    base_state_version: int = 0
    state: dict[str, Any] | None = None
    claim_token: str | None = None
    replay_response: dict[str, Any] | None = None
    checkpointed_transcript: str | None = None
    checkpointed_local_metrics: dict[str, Any] | None = None
    checkpointed_pronunciation: dict[str, Any] | None = None

    @property
    def is_replay(self) -> bool:
        return self.replay_response is not None


@dataclass(frozen=True, slots=True)
class AadharFinalizationClaim:
    base_state_version: int = 0
    state: dict[str, Any] | None = None
    claim_token: str | None = None
    replay_response: dict[str, Any] | None = None
    checkpoint_payload: dict[str, Any] | None = None

    @property
    def is_replay(self) -> bool:
        return self.replay_response is not None


class AadharPersistence(Protocol):
    scorer_db: DBSession | None
    owner_cache_key: str | None

    def create(self, *, topic: str) -> AadharId: ...
    def load(self, session_id: AadharId) -> AadharSnapshot: ...
    def claim_section(self, session_id: AadharId, section_id: str, request_hash: str) -> AadharSectionClaim: ...
    def checkpoint_transcript(self, session_id: AadharId, claim: AadharSectionClaim, transcript: str) -> None: ...
    def checkpoint_analysis(self, session_id: AadharId, claim: AadharSectionClaim, local_metrics: Mapping[str, Any] | None, pronunciation: Mapping[str, Any] | None) -> None: ...
    def complete_section(self, session_id: AadharId, claim: AadharSectionClaim, local_metrics: Mapping[str, Any], pronunciation: Mapping[str, Any], response: Mapping[str, Any]) -> dict[str, Any]: ...
    def release_section(self, session_id: AadharId, claim: AadharSectionClaim, error_code: str) -> None: ...
    def durable_evidence(self, session_id: AadharId) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]: ...
    def claim_finalization(self, session_id: AadharId) -> AadharFinalizationClaim: ...
    def checkpoint_finalization(self, session_id: AadharId, claim: AadharFinalizationClaim, payload: Mapping[str, Any]) -> None: ...
    def finalize(self, session_id: AadharId, claim: AadharFinalizationClaim, payload: Mapping[str, Any], transcript: Sequence[Mapping[str, Any]], metrics: Mapping[str, Any]) -> dict[str, Any]: ...
    def release_finalization(self, session_id: AadharId, claim_token: str) -> None: ...
    def abandon(self, session_id: AadharId) -> dict[str, Any]: ...
    def save_vocabulary(self, *, word: str, context: str, definition: str, example_usage: str) -> dict[str, Any]: ...
    def list_vocabulary(self, *, limit: int = 20, cursor: str | None = None) -> dict[str, Any]: ...
    def update_vocabulary_mastery(self, vocabulary_id: str | int, mastery_level: int) -> dict[str, Any] | None: ...


def _bounded_text(value: Any, maximum: int = MAX_TRANSCRIPT_CHARS) -> str:
    return str(value or "")[:maximum]


def _compact_string_list(value: Any, *, count: int = 20, length: int = 100) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [_bounded_text(item, length) for item in value[:count] if str(item or "").strip()]


def _compact_metrics(value: Mapping[str, Any] | None) -> dict[str, Any]:
    source = dict(value or {})
    scalar_fields = (
        "duration_seconds", "word_count", "words_per_minute", "pace_verdict",
        "filler_count", "filler_rate_per_min", "hedging_count", "stumble_count",
        "long_pause_count", "total_pause_seconds", "speaking_ratio",
    )
    result = {key: source[key] for key in scalar_fields if key in source and isinstance(source[key], (str, int, float, bool))}
    result["filler_words_found"] = _compact_string_list(source.get("filler_words_found"), count=20)
    result["likely_mispronounced"] = _compact_string_list(source.get("likely_mispronounced"), count=12)
    return result


def _compact_pronunciation(value: Mapping[str, Any] | None, *, replay: bool = False) -> dict[str, Any]:
    source = dict(value or {})
    scalar_fields = (
        "status", "reason", "provider", "locale", "Accuracy", "Fluency", "Prosody",
        "PronScore", "accuracy_score", "fluency_score", "prosody_score",
        "pronunciation_score", "assessed_word_count", "assessed_phoneme_count",
        "assessed_duration_seconds",
    )
    result = {key: source[key] for key in scalar_fields if key in source and isinstance(source[key], (str, int, float, bool, type(None)))}
    result["azure_recognition_text"] = _bounded_text(source.get("azure_recognition_text"), 512 if replay else 4_000)
    result["included_sections"] = _compact_string_list(source.get("included_sections"), count=100, length=128)
    result["excluded_sections"] = _compact_string_list(source.get("excluded_sections"), count=100, length=128)
    difficult: list[dict[str, Any]] = []
    for item in list(source.get("difficult_words") or [])[: (8 if replay else 40)]:
        if not isinstance(item, Mapping):
            continue
        compact = {}
        for key in ("word", "error_type", "phoneme", "suggestion"):
            if key in item:
                compact[key] = _bounded_text(item[key], 100)
        for key in ("accuracy_score", "score"):
            if key in item and isinstance(item[key], (int, float)):
                compact[key] = item[key]
        if compact:
            difficult.append(compact)
    result["difficult_words"] = difficult
    return result


def _section_operation_id(section_id: str) -> str:
    return f"aadhar:section:{section_id}"


def _bound_hash(kind: str, value: str) -> str:
    return hashlib.sha256(f"{kind}:{value}".encode("utf-8")).hexdigest()


class SQLAadharPersistence:
    """Development compatibility adapter around the legacy SQLite Aadhar store."""

    def __init__(self, db: DBSession) -> None:
        self.db = db
        self.scorer_db: DBSession | None = db
        self.owner_cache_key: str | None = None

    @staticmethod
    def _sid(session_id: AadharId) -> int:
        try:
            sid = int(session_id)
        except (TypeError, ValueError) as exc:
            raise AadharPersistenceError("Fundamentals session not found.") from exc
        if sid <= 0:
            raise AadharPersistenceError("Fundamentals session not found.")
        return sid

    def create(self, *, topic: str) -> int:
        return int(create_session_with_state(self.db, topic=topic).id)

    def load(self, session_id: AadharId) -> AadharSnapshot:
        sid = self._sid(session_id)
        session = self.db.query(Session).filter(Session.id == sid, Session.session_type == MODE).first()
        if session is None:
            raise AadharPersistenceError("Fundamentals session not found.")
        _rows, transcript, metrics, pronunciation = sql_durable_evidence(self.db, sid)
        from app.models import AadharSessionState
        state = self.db.query(AadharSessionState).filter(AadharSessionState.session_id == sid).first()
        return AadharSnapshot(
            sid, str(session.status), int(getattr(state, "state_version", 0) or 0),
            str(session.topic or "Spoken English fundamentals"), transcript, metrics,
            pronunciation, dict(state.final_report) if state and state.final_report else None,
        )

    def claim_section(self, session_id: AadharId, section_id: str, request_hash: str) -> AadharSectionClaim:
        try:
            claim = sql_claim_section(self.db, self._sid(session_id), section_id, request_hash)
        except AadharOperationConflict as exc:
            raise AadharPersistenceError(str(exc)) from exc
        return AadharSectionClaim(
            section_id, request_hash, claim_token=claim.claim_token,
            replay_response=claim.replay_response,
            checkpointed_transcript=claim.checkpointed_transcript,
            checkpointed_local_metrics=claim.checkpointed_local_metrics,
            checkpointed_pronunciation=claim.checkpointed_pronunciation,
        )

    def checkpoint_transcript(self, session_id: AadharId, claim: AadharSectionClaim, transcript: str) -> None:
        sql_checkpoint_transcript(self.db, session_id=self._sid(session_id), client_section_id=claim.operation_id, claim_token=str(claim.claim_token), transcript=transcript)

    def checkpoint_analysis(self, session_id: AadharId, claim: AadharSectionClaim, local_metrics: Mapping[str, Any] | None, pronunciation: Mapping[str, Any] | None) -> None:
        sql_checkpoint_analysis(self.db, session_id=self._sid(session_id), client_section_id=claim.operation_id, claim_token=str(claim.claim_token), local_metrics=dict(local_metrics) if local_metrics is not None else None, pronunciation=dict(pronunciation) if pronunciation is not None else None)

    def complete_section(self, session_id: AadharId, claim: AadharSectionClaim, local_metrics: Mapping[str, Any], pronunciation: Mapping[str, Any], response: Mapping[str, Any]) -> dict[str, Any]:
        return sql_complete_section(self.db, session_id=self._sid(session_id), client_section_id=claim.operation_id, claim_token=str(claim.claim_token), local_metrics=dict(local_metrics), pronunciation=dict(pronunciation), response=dict(response))

    def release_section(self, session_id: AadharId, claim: AadharSectionClaim, error_code: str) -> None:
        sql_release_section(self.db, self._sid(session_id), claim.operation_id, str(claim.claim_token), error_code)

    def durable_evidence(self, session_id: AadharId) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
        _rows, transcript, metrics, pronunciation = sql_durable_evidence(self.db, self._sid(session_id))
        return transcript, metrics, pronunciation

    def claim_finalization(self, session_id: AadharId) -> AadharFinalizationClaim:
        try:
            claim = sql_claim_finalization(self.db, self._sid(session_id))
        except AadharOperationConflict as exc:
            raise AadharPersistenceError(str(exc)) from exc
        return AadharFinalizationClaim(claim_token=claim.claim_token, replay_response=claim.replay_response, checkpoint_payload=claim.checkpoint_payload)

    def checkpoint_finalization(self, session_id: AadharId, claim: AadharFinalizationClaim, payload: Mapping[str, Any]) -> None:
        sql_checkpoint_finalization(self.db, session_id=self._sid(session_id), claim_token=str(claim.claim_token), payload=dict(payload))

    def finalize(self, session_id: AadharId, claim: AadharFinalizationClaim, payload: Mapping[str, Any], transcript: Sequence[Mapping[str, Any]], metrics: Mapping[str, Any]) -> dict[str, Any]:
        return sql_finalize_session(self.db, session_id=self._sid(session_id), claim_token=str(claim.claim_token), payload=dict(payload), transcript=[dict(item) for item in transcript], metrics=dict(metrics))

    def release_finalization(self, session_id: AadharId, claim_token: str) -> None:
        sql_release_finalization(self.db, self._sid(session_id), claim_token)

    def abandon(self, session_id: AadharId) -> dict[str, Any]:
        snapshot = self.load(session_id)
        if snapshot.status == "completed":
            raise AadharPersistenceError("A completed Fundamentals session cannot be abandoned.")
        session = self.db.query(Session).filter(Session.id == self._sid(session_id), Session.session_type == MODE).one()
        if session.status != "abandoned":
            session.status = "abandoned"
            session.end_time = session.end_time or datetime.utcnow()
            self.db.commit()
        return {"session_id": snapshot.session_id, "status": "abandoned", "report": None}

    def save_vocabulary(self, *, word: str, context: str, definition: str, example_usage: str) -> dict[str, Any]:
        existing = self.db.query(Vocabulary.id).filter(func.lower(Vocabulary.word) == word.lower()).first()
        row = VocabularyRepository.add(self.db, word=word, context=context, definition=definition, example_usage=example_usage)
        return {"id": row.id, "word": row.word, "saved": existing is None, "already_saved": existing is not None, "context": row.context, "definition": row.definition, "example_usage": row.example_usage, "mastery_level": row.mastery_level}

    def list_vocabulary(self, *, limit: int = 20, cursor: str | None = None) -> dict[str, Any]:
        rows = VocabularyRepository.get_learning(self.db, limit=limit)
        return {"items": [{"id": row.id, "word": row.word, "context": row.context, "definition": row.definition, "example_usage": row.example_usage, "mastery_level": row.mastery_level} for row in rows], "cursor": None}

    def update_vocabulary_mastery(self, vocabulary_id: str | int, mastery_level: int) -> dict[str, Any] | None:
        try:
            row = VocabularyRepository.update_mastery(self.db, int(vocabulary_id), mastery_level)
        except (TypeError, ValueError):
            return None
        return None if row is None else {"id": row.id, "word": row.word, "context": row.context, "definition": row.definition, "example_usage": row.example_usage, "mastery_level": row.mastery_level}


class DynamoDBAadharPersistence:
    """Owner-scoped, restart-safe Aadhar adapter over generic DynamoDB primitives."""

    def __init__(self, repository: DynamoDBRepository, user: UserContext) -> None:
        self.repository = repository
        self.user = user
        self.scorer_db: DBSession | None = None
        self.owner_cache_key: str | None = user.user_id

    @staticmethod
    def _translate(exc: Exception) -> AadharPersistenceError:
        replacements = {
            "Session does not exist in this owner partition.": "Fundamentals session not found.",
            "Session mode does not match expected mode.": "Fundamentals session not found.",
            "Session is not active.": "Fundamentals session is not active.",
            "Operation ID was already used for a different request.": "client_section_id was already used for different audio.",
            "Another session operation is still processing.": "Another fundamentals section is processing; retry shortly.",
            "Operation is already in progress.": "Another fundamentals section is processing; retry shortly.",
        }
        return AadharPersistenceError(replacements.get(str(exc), str(exc)))

    def create(self, *, topic: str) -> str:
        self.repository.ensure_profile(self.user)
        created = self.repository.create_session(
            self.user, mode=MODE, title=_bounded_text(topic, 200),
            metadata={"difficulty_level": 3},
            initial_state={"schema_version": 1, "prompt": _bounded_text(topic, 200), "completed_sections": 0, "finalization_status": "idle", "finalization_payload": None},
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
        raise AadharPersistenceError("Fundamentals session exceeds the supported section count.")

    @staticmethod
    def _evidence_from_sections(rows: Sequence[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
        transcript: list[dict[str, Any]] = []
        metrics_items: list[dict[str, Any]] = []
        pronunciation_items: list[dict[str, Any]] = []
        for row in rows:
            section = dict(row.get("section") or {})
            text = str(section.get("transcript") or "")
            section_id = str(section.get("client_section_id") or row.get("operation_id") or "")
            if text.strip():
                transcript.append({"role": "user", "text": text, "timestamp": row.get("created_at"), "client_section_id": section_id})
            metrics_items.append(dict(section.get("local_metrics") or {}))
            pronunciation = dict(section.get("pronunciation") or {})
            pronunciation["section_id"] = section_id
            pronunciation_items.append(pronunciation)
        return transcript, aggregate_speech_metrics(metrics_items).to_dict(), aggregate_pronunciation(pronunciation_items)

    def load(self, session_id: AadharId) -> AadharSnapshot:
        sid = str(session_id)
        meta = self.repository.get_session_meta(self.user, sid, consistent=True)
        state_record = self.repository.get_session_state(self.user, sid, consistent=True)
        if meta is None or state_record is None or meta.get("mode") != MODE:
            raise AadharPersistenceError("Fundamentals session not found.")
        transcript, metrics, pronunciation = self._evidence_from_sections(self._sections(sid))
        report_record = self.repository.get_report(self.user, sid, consistent=True)
        report = dict(report_record.get("report") or {}) if report_record else None
        state = dict(state_record.get("state") or {})
        return AadharSnapshot(sid, str(state_record.get("status")), int(state_record.get("version") or 0), str(state.get("prompt") or meta.get("title") or "Spoken English fundamentals"), transcript, metrics, pronunciation, report)

    def claim_section(self, session_id: AadharId, section_id: str, request_hash: str) -> AadharSectionClaim:
        sid = str(session_id)
        operation_id = _section_operation_id(section_id)
        bound_hash = _bound_hash(SECTION_OPERATION_KIND, request_hash)
        deadline = time.monotonic() + CLAIM_WAIT_SECONDS
        while True:
            try:
                claimed = self.repository.claim_session_operation(self.user, sid, operation_id=operation_id, operation_kind=SECTION_OPERATION_KIND, request_hash=bound_hash, lease_seconds=SECTION_LEASE_SECONDS, expected_mode=MODE)
                state = dict(claimed.state or {})
                if state.get("finalization_payload"):
                    if claimed.claim_token:
                        self.repository.release_session_operation(self.user, sid, operation_id, operation_kind=SECTION_OPERATION_KIND, claim_token=claimed.claim_token)
                    raise AadharPersistenceError("Fundamentals scoring is checkpointed; retry finalization before adding sections.")
                checkpoint = dict(state.get("section_checkpoint") or {})
                if checkpoint and checkpoint.get("operation_id") != operation_id:
                    if claimed.claim_token:
                        self.repository.release_session_operation(self.user, sid, operation_id, operation_kind=SECTION_OPERATION_KIND, claim_token=claimed.claim_token)
                    raise AadharPersistenceError("Retry the previously checkpointed Fundamentals section first.")
                return AadharSectionClaim(
                    section_id, bound_hash, claimed.base_state_version, state, claimed.claim_token,
                    claimed.replay_response, checkpoint.get("transcript") if checkpoint else None,
                    dict(checkpoint.get("local_metrics")) if checkpoint.get("local_metrics") is not None else None,
                    dict(checkpoint.get("pronunciation")) if checkpoint.get("pronunciation") is not None else None,
                )
            except OperationConflict as exc:
                if "different request" in str(exc) or time.monotonic() >= deadline:
                    raise self._translate(exc) from exc
                time.sleep(CLAIM_POLL_SECONDS)
            except (SessionConflict, StateConflict) as exc:
                raise self._translate(exc) from exc

    def _checkpoint_state(self, session_id: AadharId, claim: AadharSectionClaim, updates: Mapping[str, Any]) -> None:
        current = self.repository.get_session_state(self.user, str(session_id), consistent=True)
        if current is None:
            raise AadharPersistenceError("Fundamentals session not found.")
        state = dict(current.get("state") or claim.state or {})
        checkpoint = dict(state.get("section_checkpoint") or {})
        checkpoint.update({"operation_id": _section_operation_id(claim.operation_id), "request_hash": claim.request_hash, **dict(updates)})
        state["section_checkpoint"] = checkpoint
        try:
            self.repository.checkpoint_session_operation(self.user, str(session_id), operation_kind=SECTION_OPERATION_KIND, claim_token=str(claim.claim_token), expected_state_version=claim.base_state_version, state=state)
        except (OperationConflict, StateConflict, ItemTooLarge) as exc:
            raise self._translate(exc) from exc

    def checkpoint_transcript(self, session_id: AadharId, claim: AadharSectionClaim, transcript: str) -> None:
        self._checkpoint_state(session_id, claim, {"transcript": _bounded_text(transcript)})

    def checkpoint_analysis(self, session_id: AadharId, claim: AadharSectionClaim, local_metrics: Mapping[str, Any] | None, pronunciation: Mapping[str, Any] | None) -> None:
        updates: dict[str, Any] = {}
        if local_metrics is not None:
            updates["local_metrics"] = _compact_metrics(local_metrics)
        if pronunciation is not None:
            updates["pronunciation"] = _compact_pronunciation(pronunciation)
        self._checkpoint_state(session_id, claim, updates)

    def durable_evidence(self, session_id: AadharId) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
        return self._evidence_from_sections(self._sections(str(session_id)))

    def complete_section(self, session_id: AadharId, claim: AadharSectionClaim, local_metrics: Mapping[str, Any], pronunciation: Mapping[str, Any], response: Mapping[str, Any]) -> dict[str, Any]:
        sid = str(session_id)
        current = self.repository.get_session_state(self.user, sid, consistent=True)
        if current is None:
            raise AadharPersistenceError("Fundamentals session not found.")
        state = dict(current.get("state") or claim.state or {})
        checkpoint = dict(state.get("section_checkpoint") or {})
        transcript_text = _bounded_text(checkpoint.get("transcript"))
        metrics = _compact_metrics(local_metrics)
        evidence = _compact_pronunciation(pronunciation)
        prior_rows = self._sections(sid)
        synthetic = [*prior_rows, {"operation_id": claim.operation_id, "created_at": datetime.now(UTC).isoformat(), "section": {"client_section_id": claim.operation_id, "transcript": transcript_text, "local_metrics": metrics, "pronunciation": evidence}}]
        _transcript, aggregate_metrics, _aggregate_pronunciation = self._evidence_from_sections(synthetic)
        replay_pronunciation = _compact_pronunciation(evidence, replay=True)
        public_response = dict(response)
        public_response["user_text"] = _bounded_text(public_response.get("user_text"), 3_000)
        public_response["response_text"] = _bounded_text(public_response.get("response_text"), 1_000)
        payload = {**public_response, "client_section_id": claim.operation_id, "replayed": False, "metrics": aggregate_metrics, "pronunciation": replay_pronunciation, "word_count": aggregate_metrics.get("word_count", 0), "duration_seconds": aggregate_metrics.get("duration_seconds", 0.0), "words_per_minute": aggregate_metrics.get("words_per_minute", 0.0), "pace_verdict": aggregate_metrics.get("pace_verdict", "unknown"), "filler_count": aggregate_metrics.get("filler_count", 0)}
        payload["audio_base64"] = ""
        section = {"client_section_id": claim.operation_id, "transcript": transcript_text, "local_metrics": metrics, "pronunciation": evidence}
        state.pop("section_checkpoint", None)
        state["completed_sections"] = int(state.get("completed_sections") or 0) + 1
        try:
            try:
                serialize_item({"pk": "x", "sk": "x", "entity_type": "operation", "response": payload})
            except ItemTooLarge:
                payload["user_text"] = _bounded_text(payload.get("user_text"), 1_000)
                payload["response_text"] = ""
                payload["pronunciation"] = _compact_pronunciation(evidence, replay=True)
                payload["pronunciation"]["azure_recognition_text"] = _bounded_text(
                    payload["pronunciation"].get("azure_recognition_text"), 256
                )
                payload["pronunciation"]["difficult_words"] = []
                serialize_item({"pk": "x", "sk": "x", "entity_type": "operation", "response": payload})
            self.repository.complete_session_section(self.user, sid, _section_operation_id(claim.operation_id), request_hash=claim.request_hash, operation_kind=SECTION_OPERATION_KIND, claim_token=str(claim.claim_token), expected_state_version=claim.base_state_version, state=state, section=section, response=payload)
        except (OperationConflict, StateConflict, ItemTooLarge) as exc:
            raise self._translate(exc) from exc
        return payload

    def release_section(self, session_id: AadharId, claim: AadharSectionClaim, error_code: str) -> None:
        try:
            self.repository.release_session_operation(self.user, str(session_id), _section_operation_id(claim.operation_id), operation_kind=SECTION_OPERATION_KIND, claim_token=str(claim.claim_token))
        except OperationConflict:
            pass

    def claim_finalization(self, session_id: AadharId) -> AadharFinalizationClaim:
        snapshot = self.load(session_id)
        if snapshot.status == "completed" and snapshot.report:
            return AadharFinalizationClaim(snapshot.version, replay_response=snapshot.report)
        if snapshot.status != "active":
            raise AadharPersistenceError("Fundamentals session cannot be finalized.")
        request_hash = _bound_hash(FINALIZE_OPERATION_KIND, str(session_id))
        deadline = time.monotonic() + CLAIM_WAIT_SECONDS
        while True:
            try:
                claimed = self.repository.claim_session_operation(self.user, str(session_id), operation_id=FINALIZE_OPERATION_ID, operation_kind=FINALIZE_OPERATION_KIND, request_hash=request_hash, lease_seconds=FINALIZATION_LEASE_SECONDS, expected_mode=MODE)
                if claimed.is_replay:
                    report = self.load(session_id).report
                    if report is None:
                        raise AadharPersistenceError("Fundamentals finalization is incomplete; retry shortly.")
                    return AadharFinalizationClaim(claimed.base_state_version, claimed.state, replay_response=report)
                state = dict(claimed.state or {})
                return AadharFinalizationClaim(claimed.base_state_version, state, claimed.claim_token, checkpoint_payload=dict(state.get("finalization_payload")) if state.get("finalization_payload") else None)
            except OperationConflict as exc:
                if time.monotonic() >= deadline:
                    raise self._translate(exc) from exc
                time.sleep(CLAIM_POLL_SECONDS)
            except (SessionConflict, StateConflict) as exc:
                raise self._translate(exc) from exc

    def checkpoint_finalization(self, session_id: AadharId, claim: AadharFinalizationClaim, payload: Mapping[str, Any]) -> None:
        state = dict(claim.state or {})
        state["finalization_status"] = "processing"
        state["finalization_payload"] = dict(payload)
        try:
            self.repository.checkpoint_session_operation(self.user, str(session_id), operation_kind=FINALIZE_OPERATION_KIND, claim_token=str(claim.claim_token), expected_state_version=claim.base_state_version, state=state)
        except (OperationConflict, StateConflict, ItemTooLarge) as exc:
            raise self._translate(exc) from exc

    @staticmethod
    def _progress_values(current: Mapping[str, Any] | None, score: float) -> dict[str, Any]:
        count = int((current or {}).get("completed_sessions") or 0)
        average = float((current or {}).get("average_score") or 0)
        next_count = count + 1
        return {"completed_sessions": next_count, "average_score": round(((average * count) + score) / next_count, 2), "latest_score": score, "previous_score": (current or {}).get("latest_score")}

    def finalize(self, session_id: AadharId, claim: AadharFinalizationClaim, payload: Mapping[str, Any], transcript: Sequence[Mapping[str, Any]], metrics: Mapping[str, Any]) -> dict[str, Any]:
        entries = [dict(item) for item in transcript]
        measured = dict(metrics)
        if not has_meaningful_participant_evidence(entries) or not has_sufficient_participant_substance(entries, float(measured.get("duration_seconds") or 0.0)):
            raise AadharPersistenceError(f"Please speak for a little longer — at least {MIN_PARTICIPANT_WORDS} words or {int(MIN_PARTICIPANT_SPEAKING_SECONDS)} seconds are needed.")
        mode_progress = self.repository.get_progress(self.user, scope="mode", mode=MODE, consistent=True)
        overall_progress = self.repository.get_progress(self.user, scope="overall", consistent=True)
        score = float(payload["overall_score"])
        progress = [
            ProgressProjection(scope="mode", mode=MODE, expected_version=int((mode_progress or {}).get("version") or 0), values={**self._progress_values(mode_progress, score), "category_scores": dict(payload.get("category_scores") or {})}),
            ProgressProjection(scope="overall", expected_version=int((overall_progress or {}).get("version") or 0), values=self._progress_values(overall_progress, score)),
        ]
        profile = self.repository.ensure_profile(self.user)
        weaknesses = list(profile.get("weaknesses") or [])
        for action in payload.get("top_actions") or []:
            tagged = f"[{MODE}] {action}"
            if tagged not in weaknesses:
                weaknesses.append(tagged)
        state = dict(claim.state or {})
        state["finalization_status"] = "completed"
        state["finalization_payload"] = None
        try:
            result = self.repository.finalize_claimed_session(self.user, str(session_id), operation_id=FINALIZE_OPERATION_ID, operation_kind=FINALIZE_OPERATION_KIND, claim_token=str(claim.claim_token), expected_state_version=claim.base_state_version, state=state, report=dict(payload), progress=progress, profile_values={"weaknesses": weaknesses[-15:]})
        except (FinalizationConflict, OperationConflict, StateConflict, ItemTooLarge) as exc:
            raise self._translate(exc) from exc
        return dict(result.report.get("report") or {})

    def release_finalization(self, session_id: AadharId, claim_token: str) -> None:
        try:
            self.repository.release_session_operation(self.user, str(session_id), FINALIZE_OPERATION_ID, operation_kind=FINALIZE_OPERATION_KIND, claim_token=claim_token)
        except OperationConflict:
            pass

    def abandon(self, session_id: AadharId) -> dict[str, Any]:
        snapshot = self.load(session_id)
        try:
            self.repository.abandon_session(self.user, str(session_id), expected_state_version=snapshot.version, expected_mode=MODE)
        except (OperationConflict, SessionConflict, StateConflict) as exc:
            raise self._translate(exc) from exc
        return {"session_id": str(session_id), "status": "abandoned", "report": None}

    @staticmethod
    def _vocabulary_record(record: Mapping[str, Any]) -> dict[str, Any]:
        return {"id": str(record.get("normalized_word") or record.get("word") or ""), "word": record.get("word", ""), "context": record.get("context", ""), "definition": record.get("definition", ""), "example_usage": record.get("example_usage", ""), "mastery_level": int(record.get("mastery_level") or 1), "version": int(record.get("version") or 1)}

    def save_vocabulary(self, *, word: str, context: str, definition: str, example_usage: str) -> dict[str, Any]:
        try:
            record = self.repository.upsert_vocabulary(self.user, word=word, context=context, definition=definition, example_usage=example_usage)
        except (VocabularyConflict, ItemTooLarge) as exc:
            raise self._translate(exc) from exc
        result = self._vocabulary_record(record)
        result.update({"saved": result["version"] == 1, "already_saved": result["version"] > 1})
        return result

    def list_vocabulary(self, *, limit: int = 20, cursor: str | None = None) -> dict[str, Any]:
        learning: list[dict[str, Any]] = []
        next_cursor = cursor
        for _page in range(10):
            page = self.repository.list_vocabulary(
                self.user,
                limit=max(1, min(100, limit - len(learning))),
                cursor=next_cursor,
            )
            learning.extend(
                self._vocabulary_record(item)
                for item in page.items
                if int(item.get("mastery_level") or 1) < 4
            )
            next_cursor = page.cursor
            if len(learning) >= limit or next_cursor is None:
                break
        return {"items": learning[:limit], "cursor": next_cursor}

    def update_vocabulary_mastery(self, vocabulary_id: str | int, mastery_level: int) -> dict[str, Any] | None:
        try:
            record = self.repository.update_vocabulary_mastery(self.user, str(vocabulary_id), mastery_level=mastery_level)
        except (VocabularyConflict, ItemTooLarge) as exc:
            raise self._translate(exc) from exc
        return None if record is None else self._vocabulary_record(record)


def get_aadhar_persistence(request: Request):
    """Resolve verified owner persistence without opening SQLite in DynamoDB mode."""
    from fastapi import HTTPException

    from app.config import settings
    from app.dynamodb_dependencies import get_current_user

    user = get_current_user(request)
    backend = settings.persistence_backend.strip().lower()
    if backend == "dynamodb":
        repository = getattr(request.app.state, "dynamodb_repository", None)
        if not isinstance(repository, DynamoDBRepository):
            raise HTTPException(status_code=503, detail="Persistence service unavailable.")
        yield DynamoDBAadharPersistence(repository, user)
        return
    if backend == "sqlite" and settings.is_development:
        from app.database import SessionLocal, require_local_sqlite

        require_local_sqlite()
        db = SessionLocal()
        try:
            yield SQLAadharPersistence(db)
        finally:
            db.close()
        return
    raise HTTPException(status_code=503, detail="Persistence service unavailable.")
