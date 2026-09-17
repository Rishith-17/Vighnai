"""Owner-scoped persistence for turn-based dialogue modes.

Conversation, confidence, and social roleplay share one shape: a durable model
context, an append-only transcript, and a single scored report. They previously
kept live engines in module-level dicts keyed by an unowned integer session ID,
which both lost sessions on restart and let any authenticated caller address
another user's session. This layer makes each mode stateless and owner-scoped.
"""

from __future__ import annotations

import hashlib
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator, Mapping, Protocol, Sequence

from fastapi import Request
from sqlalchemy.orm import Session as DBSession

from app.auth import UserContext
from app.dynamodb_repository import (
    DynamoDBRepository,
    FinalizationConflict,
    OperationConflict,
    ProgressProjection,
    SessionConflict,
    StateConflict,
)

DIALOGUE_MODES = (
    "conversation",
    "confidence",
    "social",
    "presentation",
    "resume_interview",
    "group_discussion",
)
TURN_LEASE_SECONDS = 300
FINALIZATION_LEASE_SECONDS = 300
CLAIM_WAIT_SECONDS = 20.0
CLAIM_POLL_SECONDS = 0.05

# Durable model context is bounded so STATE always stays well inside its ceiling.
MAX_CONTEXT_MESSAGES = 20
MAX_CONTEXT_MESSAGE_CHARS = 1_500
MAX_SYSTEM_PROMPT_CHARS = 6_000
MAX_TURN_TEXT_CHARS = 4_000
MAX_TRANSCRIPT_PAGES = 10


class DialoguePersistenceError(ValueError):
    """A dialogue resource or durable transition is unavailable."""


@dataclass(frozen=True, slots=True)
class DialogueSnapshot:
    session_id: str | int
    status: str
    version: int
    state: dict[str, Any] = field(default_factory=dict)
    transcript: list[dict[str, Any]] = field(default_factory=list)
    report: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class DialogueClaim:
    operation_id: str
    operation_kind: str
    request_hash: str
    base_state_version: int = 0
    state: dict[str, Any] = field(default_factory=dict)
    claim_token: str | None = None
    replay_response: dict[str, Any] | None = None

    @property
    def is_replay(self) -> bool:
        return self.replay_response is not None


def turn_operation_id(client_turn_id: str) -> str:
    return f"dialogue:turn:{client_turn_id}"


def bound_request_hash(operation_kind: str, payload_hash: str) -> str:
    """Bind a replay key to both its content and the operation that consumes it."""
    return hashlib.sha256(f"{operation_kind}:{payload_hash}".encode("utf-8")).hexdigest()


def bounded_text(value: Any, maximum: int) -> str:
    return str(value or "")[:maximum]


def bounded_context(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Keep only the most recent, length-capped model messages."""
    trimmed = list(messages)[-MAX_CONTEXT_MESSAGES:]
    return [
        {
            "role": "assistant" if str(item.get("role")) == "assistant" else "user",
            "content": bounded_text(item.get("content"), MAX_CONTEXT_MESSAGE_CHARS),
        }
        for item in trimmed
        if str(item.get("content") or "").strip()
    ]


def bounded_turn_entries(entries: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Bound transcript entries while preserving fields report rules depend on.

    ``phase`` in particular is required evidence: interview scoring refuses a
    report until every assessed phase appears in the durable transcript.
    """
    bounded: list[dict[str, Any]] = []
    for item in entries:
        if not str(item.get("text") or "").strip():
            continue
        entry: dict[str, Any] = {
            "role": "assistant" if str(item.get("role")) == "assistant" else "user",
            "text": bounded_text(item.get("text"), MAX_TURN_TEXT_CHARS),
            "timestamp": item.get("timestamp"),
        }
        phase = str(item.get("phase") or "").strip()
        if phase:
            entry["phase"] = phase[:60]
        # Group Discussion transcript entries carry the speaking participant's
        # name; preserve it so the multi-speaker transcript survives round-trips.
        speaker = str(item.get("speaker") or "").strip()
        if speaker:
            entry["speaker"] = speaker[:40]
        bounded.append(entry)
    return bounded


class DialoguePersistence(Protocol):
    scorer_db: DBSession | None
    mode: str
    owner_cache_key: str | None

    def create(self, *, title: str, difficulty: int, state: Mapping[str, Any]) -> str | int: ...
    def load(self, session_id: str | int) -> DialogueSnapshot: ...
    def profile_values(self) -> dict[str, Any]: ...
    def claim_turn(self, session_id: str | int, client_turn_id: str, request_hash: str) -> DialogueClaim: ...
    def complete_turn(self, session_id: str | int, claim: DialogueClaim, state: Mapping[str, Any], turn_entries: Sequence[Mapping[str, Any]], response: Mapping[str, Any]) -> None: ...
    def release_turn(self, session_id: str | int, claim: DialogueClaim) -> None: ...
    def heartbeat(self, session_id: str | int, claim: DialogueClaim) -> Iterator[None]: ...
    def claim_finalization(self, session_id: str | int) -> DialogueClaim: ...
    def checkpoint_finalization(self, session_id: str | int, claim: DialogueClaim, state: Mapping[str, Any]) -> None: ...
    def finalize(self, session_id: str | int, claim: DialogueClaim, state: Mapping[str, Any], report: Mapping[str, Any], *, transcript: Sequence[Mapping[str, Any]], minimum_turns: int = 1, speaking_duration_seconds: float = 0.0) -> dict[str, Any]: ...
    def release_finalization(self, session_id: str | int, claim: DialogueClaim) -> None: ...
    def abandon(self, session_id: str | int) -> dict[str, Any]: ...
    def get_feedback(self, session_id: str | int) -> dict[str, Any] | None: ...
    def save_feedback(self, session_id: str | int, feedback: Mapping[str, Any]) -> None: ...


class SQLDialoguePersistence:
    """Development compatibility adapter over the legacy SQLite session schema."""

    def __init__(self, db: DBSession, mode: str) -> None:
        self.db = db
        self.mode = mode
        self.scorer_db: DBSession | None = db
        self.owner_cache_key: str | None = None

    @staticmethod
    def _sid(session_id: str | int) -> int:
        try:
            sid = int(session_id)
        except (TypeError, ValueError) as exc:
            raise DialoguePersistenceError("Dialogue session not found.") from exc
        if sid <= 0:
            raise DialoguePersistenceError("Dialogue session not found.")
        return sid

    def _state_row(self, session_id: int):
        from app.models import DialogueSessionState

        return (
            self.db.query(DialogueSessionState)
            .filter(DialogueSessionState.session_id == session_id)
            .first()
        )

    def create(self, *, title: str, difficulty: int, state: Mapping[str, Any]) -> int:
        from app.models import DialogueSessionState
        from app.repositories import SessionRepository

        session = SessionRepository.create(
            self.db, session_type=self.mode, topic=title, difficulty_level=difficulty
        )
        durable = dict(state)
        transcript = list(durable.pop("transcript", None) or [])
        self.db.add(DialogueSessionState(
            session_id=int(session.id), mode=self.mode, state=durable, transcript=transcript,
        ))
        self.db.commit()
        return int(session.id)

    def load(self, session_id: str | int) -> DialogueSnapshot:
        from app.repositories import SessionRepository

        sid = self._sid(session_id)
        session = SessionRepository.get(self.db, sid)
        if session is None or session.session_type != self.mode:
            raise DialoguePersistenceError("Dialogue session not found.")
        row = self._state_row(sid)
        return DialogueSnapshot(
            session_id=sid,
            status=str(session.status),
            version=0,
            state=dict((row.state if row else None) or {}),
            transcript=list((row.transcript if row else None) or session.transcript or []),
            report=dict(row.final_report) if row and row.final_report else None,
        )

    def profile_values(self) -> dict[str, Any]:
        from app.owner_persistence import SQLOwnerPersistence

        return dict(SQLOwnerPersistence(self.db).get_profile().values)

    def claim_turn(self, session_id: str | int, client_turn_id: str, request_hash: str) -> DialogueClaim:
        snapshot = self.load(session_id)
        if snapshot.status != "active":
            raise DialoguePersistenceError("Dialogue session is not active.")
        operation_id = turn_operation_id(client_turn_id)
        # Replay the same turn ID rather than recording it twice, so local
        # development matches the owner-scoped production guarantee.
        recorded = dict(snapshot.state.get("turn_responses") or {}).get(operation_id)
        if recorded is not None:
            if str(recorded.get("request_hash") or "") != request_hash:
                raise DialoguePersistenceError(
                    "client_turn_id was already used for a different spoken turn."
                )
            return DialogueClaim(
                operation_id=operation_id,
                operation_kind=f"dialogue.{self.mode}.turn.v1",
                request_hash=request_hash,
                state=snapshot.state,
                replay_response=dict(recorded.get("response") or {}),
            )
        return DialogueClaim(
            operation_id=operation_id,
            operation_kind=f"dialogue.{self.mode}.turn.v1",
            request_hash=request_hash,
            state=snapshot.state,
            claim_token="sqlite-local",
        )

    def complete_turn(self, session_id: str | int, claim: DialogueClaim, state: Mapping[str, Any], turn_entries: Sequence[Mapping[str, Any]], response: Mapping[str, Any]) -> None:
        sid = self._sid(session_id)
        row = self._state_row(sid)
        if row is None:
            raise DialoguePersistenceError("Dialogue session not found.")
        durable = dict(state)
        durable.pop("transcript", None)
        recorded = dict((row.state or {}).get("turn_responses") or {})
        recorded[claim.operation_id] = {
            "request_hash": claim.request_hash,
            "response": dict(response),
        }
        # Keep the replay map bounded like the durable operation records are.
        durable["turn_responses"] = dict(list(recorded.items())[-200:])
        row.state = durable
        row.transcript = list(row.transcript or []) + [dict(entry) for entry in turn_entries]
        self.db.commit()

    def release_turn(self, session_id: str | int, claim: DialogueClaim) -> None:
        return None

    @contextmanager
    def heartbeat(self, session_id: str | int, claim: DialogueClaim):
        yield

    def claim_finalization(self, session_id: str | int) -> DialogueClaim:
        snapshot = self.load(session_id)
        return DialogueClaim(
            operation_id="dialogue:finalize:v1",
            operation_kind=f"dialogue.{self.mode}.finalize.v1",
            request_hash="sqlite-local",
            state=snapshot.state,
            claim_token="sqlite-local",
            replay_response=snapshot.report,
        )

    def checkpoint_finalization(self, session_id: str | int, claim: DialogueClaim, state: Mapping[str, Any]) -> None:
        row = self._state_row(self._sid(session_id))
        if row is None:
            raise DialoguePersistenceError("Dialogue session not found.")
        durable = dict(state)
        durable.pop("transcript", None)
        row.state = durable
        row.finalization_payload = dict(durable.get("finalization_payload") or {}) or None
        self.db.commit()

    def finalize(
        self,
        session_id: str | int,
        claim: DialogueClaim,
        state: Mapping[str, Any],
        report: Mapping[str, Any],
        *,
        transcript: Sequence[Mapping[str, Any]],
        minimum_turns: int = 1,
        speaking_duration_seconds: float = 0.0,
    ) -> dict[str, Any]:
        from app.repositories import SessionEvidenceError, SessionRepository

        try:
            SessionRepository.complete(
                self.db,
                self._sid(session_id),
                [dict(entry) for entry in transcript],
                speaking_duration_seconds=speaking_duration_seconds,
                minimum_turns=minimum_turns,
            )
        except SessionEvidenceError as exc:
            raise DialoguePersistenceError(str(exc)) from exc
        row = self._state_row(self._sid(session_id))
        if row is not None:
            row.final_report = dict(report)
            row.finalization_payload = None
            self.db.commit()
        return dict(report)

    def release_finalization(self, session_id: str | int, claim: DialogueClaim) -> None:
        return None

    def abandon(self, session_id: str | int) -> dict[str, Any]:
        from app.repositories import SessionRepository

        sid = self._sid(session_id)
        row = self._state_row(sid)
        transcript = list((row.transcript if row else None) or [])
        session = SessionRepository.abandon(self.db, sid, transcript)
        if session is None:
            raise DialoguePersistenceError("Dialogue session not found.")
        return {"session_id": sid, "status": session.status, "report": None}

    def get_feedback(self, session_id: str | int) -> dict[str, Any] | None:
        from app.repositories import SummaryRepository

        summary = SummaryRepository.get_by_session(self.db, self._sid(session_id))
        if summary is None:
            return None
        return {
            "session_id": self._sid(session_id),
            "overall_score": summary.overall_score,
            "strongest_area": summary.strongest_area,
            "biggest_weakness": summary.biggest_weakness,
            "important_mistakes": summary.important_mistakes,
            "what_improved": summary.what_improved,
            "what_needs_work": summary.what_needs_work,
            "recommended_next_practice": summary.recommended_next_practice,
        }

    def save_feedback(self, session_id: str | int, feedback: Mapping[str, Any]) -> None:
        # The legacy analyzer already persisted its own summary rows.
        return None


class DynamoDBDialoguePersistence:
    """Owner-scoped, restart-safe dialogue adapter over shared primitives."""

    def __init__(self, repository: DynamoDBRepository, user: UserContext, mode: str) -> None:
        if mode not in DIALOGUE_MODES:
            raise ValueError("Unsupported dialogue mode.")
        self.repository = repository
        self.user = user
        self.mode = mode
        self.scorer_db: DBSession | None = None
        self.owner_cache_key: str | None = user.user_id
        self._turn_kind = f"dialogue.{mode}.turn.v1"
        self._finalize_kind = f"dialogue.{mode}.finalize.v1"
        self._finalize_id = "dialogue:finalize:v1"

    def _translate(self, exc: Exception) -> DialoguePersistenceError:
        replacements = {
            "Session does not exist in this owner partition.": "Dialogue session not found.",
            "Session mode does not match expected mode.": "Dialogue session not found.",
            "Session is not active.": "Dialogue session is not active.",
            "Operation ID was already used for a different request.": "client_turn_id was already used for a different spoken turn.",
            "Another session operation is still processing.": "Another turn is still processing; retry shortly.",
            "Operation is already in progress.": "Another turn is still processing; retry shortly.",
        }
        return DialoguePersistenceError(replacements.get(str(exc), str(exc)))

    @staticmethod
    def _durable(state: Mapping[str, Any]) -> dict[str, Any]:
        """Never store the growing transcript inside bounded session STATE."""
        durable = dict(state)
        durable.pop("transcript", None)
        durable["system_prompt"] = bounded_text(durable.get("system_prompt"), MAX_SYSTEM_PROMPT_CHARS)
        durable["context_messages"] = bounded_context(durable.get("context_messages") or [])
        durable["opening_transcript"] = bounded_turn_entries(durable.get("opening_transcript") or [])
        return durable

    def create(self, *, title: str, difficulty: int, state: Mapping[str, Any]) -> str:
        self.repository.ensure_profile(self.user)
        durable = self._durable(state)
        durable["opening_transcript"] = bounded_turn_entries(state.get("transcript") or [])
        created = self.repository.create_session(
            self.user,
            mode=self.mode,
            title=bounded_text(title, 200),
            metadata={"difficulty_level": int(difficulty)},
            initial_state=durable,
        )
        return created.session_id

    def load(self, session_id: str | int) -> DialogueSnapshot:
        sid = str(session_id)
        meta = self.repository.get_session_meta(self.user, sid, consistent=True)
        record = self.repository.get_session_state(self.user, sid, consistent=True)
        if meta is None or record is None or meta.get("mode") != self.mode:
            raise DialoguePersistenceError("Dialogue session not found.")
        state = dict(record.get("state") or {})
        transcript = [dict(entry) for entry in state.get("opening_transcript") or []]
        cursor: str | None = None
        for _page in range(MAX_TRANSCRIPT_PAGES):
            page = self.repository.list_session_turns(self.user, sid, limit=100, cursor=cursor)
            for turn in page.items:
                transcript.extend(dict(entry) for entry in turn.get("entries") or [])
            cursor = page.cursor
            if cursor is None:
                break
        if cursor is not None:
            raise DialoguePersistenceError("Dialogue transcript exceeds the supported turn count.")
        report_record = self.repository.get_report(self.user, sid, consistent=True)
        return DialogueSnapshot(
            session_id=sid,
            status=str(record.get("status")),
            version=int(record.get("version") or 0),
            state=state,
            transcript=transcript,
            report=dict(report_record.get("report") or {}) if report_record else None,
        )

    def profile_values(self) -> dict[str, Any]:
        """Expose only this owner's bounded prompt context, never another's."""
        from app.owner_persistence import DynamoDBOwnerPersistence

        surface = DynamoDBOwnerPersistence(self.repository, self.user)
        values = dict(surface.get_profile().values)
        values["recent_struggles"] = [
            mistake["text"] for mistake in surface.recurring_mistakes(min_frequency=2, limit=3)
            if mistake.get("text")
        ]
        values["recent_topics"] = [
            str(session.get("topic") or "") for session in surface.recent_sessions(limit=8)
        ]
        return values

    def _claim(self, session_id: str | int, operation_id: str, kind: str, request_hash: str, lease: int) -> DialogueClaim:
        deadline = time.monotonic() + CLAIM_WAIT_SECONDS
        while True:
            try:
                claimed = self.repository.claim_session_operation(
                    self.user,
                    str(session_id),
                    operation_id=operation_id,
                    operation_kind=kind,
                    request_hash=request_hash,
                    lease_seconds=lease,
                    expected_mode=self.mode,
                )
                return DialogueClaim(
                    operation_id=operation_id,
                    operation_kind=kind,
                    request_hash=request_hash,
                    base_state_version=claimed.base_state_version,
                    state=claimed.state,
                    claim_token=claimed.claim_token,
                    replay_response=claimed.replay_response,
                )
            except OperationConflict as exc:
                if "different request" in str(exc) or time.monotonic() >= deadline:
                    raise self._translate(exc) from exc
                time.sleep(CLAIM_POLL_SECONDS)
            except (SessionConflict, StateConflict) as exc:
                raise self._translate(exc) from exc

    def claim_turn(self, session_id: str | int, client_turn_id: str, request_hash: str) -> DialogueClaim:
        return self._claim(
            session_id,
            turn_operation_id(client_turn_id),
            self._turn_kind,
            bound_request_hash(self._turn_kind, request_hash),
            TURN_LEASE_SECONDS,
        )

    def complete_turn(self, session_id: str | int, claim: DialogueClaim, state: Mapping[str, Any], turn_entries: Sequence[Mapping[str, Any]], response: Mapping[str, Any]) -> None:
        try:
            self.repository.complete_session_turn(
                self.user,
                str(session_id),
                claim.operation_id,
                request_hash=claim.request_hash,
                operation_kind=claim.operation_kind,
                claim_token=str(claim.claim_token),
                expected_state_version=claim.base_state_version,
                state=self._durable(state),
                turn_entries=bounded_turn_entries(turn_entries),
                response=dict(response),
            )
        except (OperationConflict, StateConflict) as exc:
            raise self._translate(exc) from exc

    def release_turn(self, session_id: str | int, claim: DialogueClaim) -> None:
        try:
            self.repository.release_session_operation(
                self.user, str(session_id), claim.operation_id,
                operation_kind=claim.operation_kind, claim_token=str(claim.claim_token),
            )
        except OperationConflict:
            pass

    @contextmanager
    def heartbeat(self, session_id: str | int, claim: DialogueClaim):
        lease = FINALIZATION_LEASE_SECONDS if claim.operation_kind == self._finalize_kind else TURN_LEASE_SECONDS
        try:
            self.repository.renew_session_operation(
                self.user, str(session_id), claim.operation_id,
                operation_kind=claim.operation_kind, claim_token=str(claim.claim_token),
                lease_seconds=lease,
            )
        except OperationConflict as exc:
            raise self._translate(exc) from exc
        interval = max(0.05, min(5.0, lease / 3.0))
        stopped = threading.Event()
        lost = threading.Event()

        def renew() -> None:
            while not stopped.wait(interval):
                try:
                    self.repository.renew_session_operation(
                        self.user, str(session_id), claim.operation_id,
                        operation_kind=claim.operation_kind, claim_token=str(claim.claim_token),
                        lease_seconds=lease,
                    )
                except Exception:
                    lost.set()
                    return

        worker = threading.Thread(target=renew, daemon=True, name=f"{self.mode}-dynamodb-lease")
        worker.start()
        try:
            yield
            if lost.is_set():
                raise DialoguePersistenceError("Dialogue operation ownership was lost.")
        finally:
            stopped.set()
            worker.join(timeout=max(1.0, interval * 2))

    def claim_finalization(self, session_id: str | int) -> DialogueClaim:
        snapshot = self.load(session_id)
        if snapshot.status == "abandoned":
            raise DialoguePersistenceError("An abandoned session cannot be completed.")
        if snapshot.status == "completed" and snapshot.report:
            return DialogueClaim(
                operation_id=self._finalize_id,
                operation_kind=self._finalize_kind,
                request_hash="",
                base_state_version=snapshot.version,
                state=snapshot.state,
                replay_response=snapshot.report,
            )
        claim = self._claim(
            session_id,
            self._finalize_id,
            self._finalize_kind,
            bound_request_hash(self._finalize_kind, str(session_id)),
            FINALIZATION_LEASE_SECONDS,
        )
        if claim.is_replay:
            report = self.load(session_id).report
            if report is None:
                raise DialoguePersistenceError("Finalization is incomplete; retry shortly.")
            return DialogueClaim(
                operation_id=claim.operation_id, operation_kind=claim.operation_kind,
                request_hash=claim.request_hash, base_state_version=claim.base_state_version,
                state=claim.state, replay_response=report,
            )
        return claim

    def checkpoint_finalization(self, session_id: str | int, claim: DialogueClaim, state: Mapping[str, Any]) -> None:
        try:
            self.repository.checkpoint_session_operation(
                self.user, str(session_id),
                operation_kind=claim.operation_kind, claim_token=str(claim.claim_token),
                expected_state_version=claim.base_state_version, state=self._durable(state),
            )
        except OperationConflict as exc:
            raise self._translate(exc) from exc

    @staticmethod
    def _progress_values(current: Mapping[str, Any] | None, score: float) -> dict[str, Any]:
        count = int((current or {}).get("completed_sessions") or 0)
        average = float((current or {}).get("average_score") or 0)
        next_count = count + 1
        return {
            "completed_sessions": next_count,
            "average_score": round(((average * count) + score) / next_count, 2),
            "latest_score": score,
            "previous_score": (current or {}).get("latest_score"),
        }

    def finalize(
        self,
        session_id: str | int,
        claim: DialogueClaim,
        state: Mapping[str, Any],
        report: Mapping[str, Any],
        *,
        transcript: Sequence[Mapping[str, Any]],
        minimum_turns: int = 1,
        speaking_duration_seconds: float = 0.0,
    ) -> dict[str, Any]:
        from app.repositories import SessionEvidenceError, require_report_eligibility

        try:
            require_report_eligibility(
                [dict(entry) for entry in transcript],
                speaking_duration_seconds=speaking_duration_seconds,
                minimum_turns=minimum_turns,
            )
        except SessionEvidenceError as exc:
            raise DialoguePersistenceError(str(exc)) from exc
        score = report.get("overall_score")
        progress: list[ProgressProjection] = []
        profile_values: dict[str, Any] | None = None
        if isinstance(score, (int, float)):
            mode_progress = self.repository.get_progress(
                self.user, scope="mode", mode=self.mode, consistent=True
            )
            overall = self.repository.get_progress(self.user, scope="overall", consistent=True)
            progress = [
                ProgressProjection(
                    scope="mode", mode=self.mode,
                    expected_version=int((mode_progress or {}).get("version") or 0),
                    values={
                        **self._progress_values(mode_progress, float(score)),
                        "category_scores": dict(report.get("category_scores") or {}),
                    },
                ),
                ProgressProjection(
                    scope="overall",
                    expected_version=int((overall or {}).get("version") or 0),
                    values=self._progress_values(overall, float(score)),
                ),
            ]
            profile = self.repository.ensure_profile(self.user)
            weaknesses = list(profile.get("weaknesses") or [])
            for action in report.get("top_actions") or []:
                tagged = f"[{self.mode}] {action}"
                if tagged not in weaknesses:
                    weaknesses.append(tagged)
            profile_values = {"weaknesses": weaknesses[-15:]}
        final_state = self._durable(state)
        final_state["finalization_status"] = "completed"
        final_state["finalization_payload"] = None
        try:
            result = self.repository.finalize_claimed_session(
                self.user,
                str(session_id),
                operation_id=claim.operation_id,
                operation_kind=claim.operation_kind,
                claim_token=str(claim.claim_token),
                expected_state_version=claim.base_state_version,
                state=final_state,
                report=dict(report),
                progress=progress,
                profile_values=profile_values,
            )
        except (FinalizationConflict, OperationConflict, StateConflict) as exc:
            raise self._translate(exc) from exc
        return dict(result.report.get("report") or {})

    def release_finalization(self, session_id: str | int, claim: DialogueClaim) -> None:
        self.release_turn(session_id, claim)

    def abandon(self, session_id: str | int) -> dict[str, Any]:
        snapshot = self.load(session_id)
        try:
            self.repository.abandon_session(
                self.user, str(session_id),
                expected_state_version=snapshot.version, expected_mode=self.mode,
            )
        except (OperationConflict, SessionConflict, StateConflict) as exc:
            raise self._translate(exc) from exc
        return {"session_id": str(session_id), "status": "abandoned", "report": None}

    def get_feedback(self, session_id: str | int) -> dict[str, Any] | None:
        record = self.repository.get_session_feedback(self.user, str(session_id), consistent=True)
        return dict(record.get("feedback") or {}) if record else None

    def save_feedback(self, session_id: str | int, feedback: Mapping[str, Any]) -> None:
        self.repository.put_session_feedback(
            self.user, str(session_id), feedback=dict(feedback)
        )


def dialogue_persistence_factory(request: Request):
    """Resolve a mode-parameterized owner surface without opening SQLite in DynamoDB mode."""
    from fastapi import HTTPException

    from app.config import settings
    from app.dynamodb_dependencies import get_current_user

    user = get_current_user(request)
    backend = settings.persistence_backend.strip().lower()
    if backend == "dynamodb":
        repository = getattr(request.app.state, "dynamodb_repository", None)
        if not isinstance(repository, DynamoDBRepository):
            raise HTTPException(status_code=503, detail="Persistence service unavailable.")

        def build(mode: str) -> DialoguePersistence:
            return DynamoDBDialoguePersistence(repository, user, mode)

        yield build
        return
    if backend == "sqlite" and settings.is_development:
        from app.database import SessionLocal, require_local_sqlite

        require_local_sqlite()
        db = SessionLocal()
        try:
            yield lambda mode: SQLDialoguePersistence(db, mode)
        finally:
            db.close()
        return
    raise HTTPException(status_code=503, detail="Persistence service unavailable.")
