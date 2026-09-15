"""Persistence boundary for owner-scoped Tark project-defense sessions."""

from __future__ import annotations

import hashlib
import hmac
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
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
from app.models import Session, TarkSessionState
from app.repositories import (
    MIN_PARTICIPANT_SPEAKING_SECONDS,
    MIN_PARTICIPANT_WORDS,
    has_meaningful_participant_evidence,
    has_sufficient_participant_substance,
)
from app.tark_store import (
    TarkOperationConflict,
    abandon_tark,
    checkpoint_finalization,
    claim_finalization,
    claim_turn,
    complete_turn,
    create_tark_session,
    finalize_tark,
    get_state,
    hash_access_token,
    persist_snapshot,
    release_finalization,
    release_turn,
    verify_access_token,
)

TARK_MODE = "project_defense"
PRESENTATION_OPERATION_KIND = "tark.presentation.turn.v1"
GRILL_OPERATION_KIND = "tark.grill.turn.v1"
GRILL_START_OPERATION_KIND = "tark.grill.start.v1"
FINALIZE_OPERATION_KIND = "tark.finalize.v1"
GRILL_START_OPERATION_ID = "tark:grill:start:v1"
FINALIZE_OPERATION_ID = "tark:finalize:v1"
TURN_LEASE_SECONDS = 300
FINALIZATION_LEASE_SECONDS = 300
CLAIM_WAIT_SECONDS = 20.0
CLAIM_POLL_SECONDS = 0.03


class TarkPersistenceError(ValueError):
    """A Tark resource or durable transition is unavailable."""


def turn_operation_id(kind: str, client_turn_id: str) -> str:
    namespace = "presentation" if kind == PRESENTATION_OPERATION_KIND else "grill"
    return f"tark:{namespace}:{client_turn_id}"


def bound_request_hash(operation_kind: str, payload_hash: str) -> str:
    return hashlib.sha256(f"{operation_kind}:{payload_hash}".encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class TarkSnapshot:
    session_id: str | int
    status: str
    version: int
    data: dict[str, Any]
    transcript: list[dict[str, Any]]
    report: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class TarkOperationClaim:
    operation_id: str
    operation_kind: str
    request_hash: str
    base_state_version: int
    state: dict[str, Any]
    claim_token: str | None = None
    replay_response: dict[str, Any] | None = None

    @property
    def is_replay(self) -> bool:
        return self.replay_response is not None


@dataclass(frozen=True, slots=True)
class TarkFinalizationClaim:
    base_state_version: int
    state: dict[str, Any]
    claim_token: str | None = None
    replay_response: dict[str, Any] | None = None

    @property
    def is_replay(self) -> bool:
        return self.replay_response is not None


class TarkPersistence(Protocol):
    scorer_db: DBSession | None

    def create(self, *, title: str, intensity: int, data: Mapping[str, Any]) -> str | int: ...
    def load(self, session_id: str | int) -> TarkSnapshot: ...
    def verify_capability(self, session_id: str | int, token: str) -> bool: ...
    def claim_operation(self, session_id: str | int, operation_id: str, operation_kind: str, request_hash: str) -> TarkOperationClaim: ...
    def heartbeat(self, session_id: str | int, operation_id: str, operation_kind: str, claim_token: str) -> Iterator[None]: ...
    def complete_operation(self, session_id: str | int, claim: TarkOperationClaim, data: Mapping[str, Any], turn_entries: Sequence[Mapping[str, Any]], response: Mapping[str, Any]) -> None: ...
    def release_operation(self, session_id: str | int, claim: TarkOperationClaim) -> None: ...
    def persist_snapshot(self, session_id: str | int, data: Mapping[str, Any], transcript: Sequence[Mapping[str, Any]]) -> None: ...
    def claim_finalization(self, session_id: str | int) -> TarkFinalizationClaim: ...
    def checkpoint_finalization(self, session_id: str | int, claim: TarkFinalizationClaim, data: Mapping[str, Any]) -> None: ...
    def finalize(self, session_id: str | int, claim: TarkFinalizationClaim, data: Mapping[str, Any], transcript: Sequence[Mapping[str, Any]], report: Mapping[str, Any]) -> dict[str, Any]: ...
    def release_finalization(self, session_id: str | int, claim_token: str) -> None: ...
    def abandon(self, session_id: str | int, data: Mapping[str, Any], transcript: Sequence[Mapping[str, Any]]) -> dict[str, Any]: ...


class SQLTarkPersistence:
    """Development compatibility adapter retaining the legacy SQLite schema."""

    def __init__(self, db: DBSession) -> None:
        self.db = db
        self.scorer_db: DBSession | None = db

    @staticmethod
    def _sid(session_id: str | int) -> int:
        try:
            sid = int(session_id)
        except (TypeError, ValueError) as exc:
            raise TarkPersistenceError("Tark session not found.") from exc
        if sid <= 0:
            raise TarkPersistenceError("Tark session not found.")
        return sid

    def create(self, *, title: str, intensity: int, data: Mapping[str, Any]) -> int:
        durable = dict(data)
        transcript = list(durable.pop("transcript", []))
        session, _state = create_tark_session(
            self.db,
            topic=title,
            intensity=intensity,
            access_token_hash=str(durable["access_token_hash"]),
            config=dict(durable["config"]),
            orchestrator_state=dict(durable["orchestrator_state"]),
            coverage=dict(durable["coverage"]),
            defense_maturity=dict(durable["defense_maturity"]),
            usage=dict(durable["usage"]),
            metrics=dict(durable["metrics"]),
            transcript=transcript,
        )
        return int(session.id)

    def load(self, session_id: str | int) -> TarkSnapshot:
        sid = self._sid(session_id)
        session = self.db.query(Session).filter(Session.id == sid).first()
        state = get_state(self.db, sid)
        if not session or session.session_type != TARK_MODE or not state:
            raise TarkPersistenceError("Tark session not found.")
        data = {
            "schema_version": int(state.schema_version),
            "access_token_hash": state.access_token_hash,
            "config": dict(state.config or {}),
            "orchestrator_state": dict(state.orchestrator_state or {}),
            "coverage": dict(state.coverage or {}),
            "defense_maturity": dict(state.defense_maturity or {}),
            "claims": list(state.claims or []),
            "usage": dict(state.usage or {}),
            "metrics": dict(state.metrics or {}),
            "finalization_status": str(state.finalization_status or "idle"),
            "finalization_payload": dict(state.finalization_payload) if state.finalization_payload else None,
        }
        return TarkSnapshot(
            session_id=sid,
            status=str(session.status),
            version=int(state.state_version or 0),
            data=data,
            transcript=list(state.transcript or []),
            report=dict(state.final_report) if state.final_report else None,
        )

    def verify_capability(self, session_id: str | int, token: str) -> bool:
        return verify_access_token(self.db, self._sid(session_id), token)

    def claim_operation(self, session_id: str | int, operation_id: str, operation_kind: str, request_hash: str) -> TarkOperationClaim:
        try:
            claimed = claim_turn(
                self.db,
                session_id=self._sid(session_id),
                client_turn_id=operation_id,
                request_hash=request_hash,
                turn_kind=operation_kind,
            )
        except TarkOperationConflict as exc:
            raise TarkPersistenceError(str(exc)) from exc
        snapshot = self.load(session_id)
        return TarkOperationClaim(
            operation_id=operation_id,
            operation_kind=operation_kind,
            request_hash=request_hash,
            base_state_version=int(claimed.base_state_version or snapshot.version),
            state=snapshot.data,
            claim_token=claimed.claim_token,
            replay_response=claimed.replay_response,
        )

    @contextmanager
    def heartbeat(self, session_id: str | int, operation_id: str, operation_kind: str, claim_token: str):
        yield

    def complete_operation(self, session_id: str | int, claim: TarkOperationClaim, data: Mapping[str, Any], turn_entries: Sequence[Mapping[str, Any]], response: Mapping[str, Any]) -> None:
        snapshot = dict(data)
        snapshot["transcript"] = list(turn_entries) if "transcript" not in snapshot else list(snapshot["transcript"])
        # The engine supplies the full transcript in compatibility mode.
        complete_turn(
            self.db,
            session_id=self._sid(session_id),
            client_turn_id=claim.operation_id,
            claim_token=str(claim.claim_token),
            base_state_version=claim.base_state_version,
            snapshot=snapshot,
            response=dict(response),
        )

    def release_operation(self, session_id: str | int, claim: TarkOperationClaim) -> None:
        release_turn(self.db, self._sid(session_id), claim.operation_id, str(claim.claim_token))

    def persist_snapshot(self, session_id: str | int, data: Mapping[str, Any], transcript: Sequence[Mapping[str, Any]]) -> None:
        snapshot = dict(data)
        snapshot["transcript"] = list(transcript)
        persist_snapshot(self.db, self._sid(session_id), snapshot)

    def claim_finalization(self, session_id: str | int) -> TarkFinalizationClaim:
        try:
            claimed = claim_finalization(self.db, self._sid(session_id))
        except TarkOperationConflict as exc:
            raise TarkPersistenceError(str(exc)) from exc
        snapshot = self.load(session_id)
        data = dict(snapshot.data)
        if claimed.checkpoint_payload:
            data["finalization_payload"] = dict(claimed.checkpoint_payload)
        return TarkFinalizationClaim(
            base_state_version=snapshot.version,
            state=data,
            claim_token=claimed.claim_token,
            replay_response=claimed.replay_response,
        )

    def checkpoint_finalization(self, session_id: str | int, claim: TarkFinalizationClaim, data: Mapping[str, Any]) -> None:
        payload = dict(data.get("finalization_payload") or {})
        checkpoint_finalization(self.db, self._sid(session_id), str(claim.claim_token), payload)

    def finalize(self, session_id: str | int, claim: TarkFinalizationClaim, data: Mapping[str, Any], transcript: Sequence[Mapping[str, Any]], report: Mapping[str, Any]) -> dict[str, Any]:
        return finalize_tark(
            self.db,
            session_id=self._sid(session_id),
            claim_token=str(claim.claim_token),
            payload=dict(report),
            transcript=[dict(entry) for entry in transcript],
            metrics=dict(data.get("metrics") or {}),
        )

    def release_finalization(self, session_id: str | int, claim_token: str) -> None:
        release_finalization(self.db, self._sid(session_id), claim_token)

    def abandon(self, session_id: str | int, data: Mapping[str, Any], transcript: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        try:
            return abandon_tark(self.db, self._sid(session_id), [dict(entry) for entry in transcript])
        except TarkOperationConflict as exc:
            raise TarkPersistenceError(str(exc)) from exc


class DynamoDBTarkPersistence:
    """Owner-scoped, stateless Tark persistence backed by DynamoDB."""

    def __init__(self, repository: DynamoDBRepository, user: UserContext) -> None:
        self.repository = repository
        self.user = user
        self.scorer_db: DBSession | None = None

    @staticmethod
    def _translate(exc: Exception) -> TarkPersistenceError:
        replacements = {
            "Session does not exist in this owner partition.": "Tark session not found.",
            "Session mode does not match expected mode.": "Tark session not found.",
            "Session is not active.": "Tark session is not active.",
            "Operation ID was already used for a different request.": "client_turn_id was already used for a different Tark submission.",
            "Another session operation is still processing.": "Another Tark operation is still processing; retry shortly.",
            "Operation is already in progress.": "Another Tark operation is still processing; retry shortly.",
        }
        return TarkPersistenceError(replacements.get(str(exc), str(exc)))

    @staticmethod
    def _durable_data(data: Mapping[str, Any]) -> dict[str, Any]:
        durable = dict(data)
        durable.pop("transcript", None)
        return durable

    def create(self, *, title: str, intensity: int, data: Mapping[str, Any]) -> str:
        self.repository.ensure_profile(self.user)
        durable = self._durable_data(data)
        transcript = list(data.get("transcript") or [])
        durable["opening_transcript"] = transcript
        created = self.repository.create_session(
            self.user,
            mode=TARK_MODE,
            title=title,
            metadata={"difficulty_level": intensity},
            initial_state=durable,
        )
        return created.session_id

    def load(self, session_id: str | int) -> TarkSnapshot:
        sid = str(session_id)
        meta = self.repository.get_session_meta(self.user, sid, consistent=True)
        state_record = self.repository.get_session_state(self.user, sid, consistent=True)
        if meta is None or state_record is None or meta.get("mode") != TARK_MODE:
            raise TarkPersistenceError("Tark session not found.")
        data = dict(state_record.get("state") or {})
        transcript = [dict(entry) for entry in data.get("opening_transcript") or []]
        cursor: str | None = None
        for _page in range(10):
            page = self.repository.list_session_turns(self.user, sid, limit=100, cursor=cursor)
            for turn in page.items:
                transcript.extend(dict(entry) for entry in turn.get("entries") or [])
            cursor = page.cursor
            if cursor is None:
                break
        if cursor is not None:
            raise TarkPersistenceError("Tark transcript exceeds the supported turn count.")
        report_record = self.repository.get_report(self.user, sid, consistent=True)
        report = dict(report_record.get("report") or {}) if report_record else None
        return TarkSnapshot(
            session_id=sid,
            status=str(state_record.get("status")),
            version=int(state_record.get("version") or 0),
            data=data,
            transcript=transcript,
            report=report,
        )

    def verify_capability(self, session_id: str | int, token: str) -> bool:
        if not token:
            return False
        snapshot = self.load(session_id)
        expected = str(snapshot.data.get("access_token_hash") or "")
        return bool(expected) and hmac.compare_digest(expected, hash_access_token(token))

    def claim_operation(self, session_id: str | int, operation_id: str, operation_kind: str, request_hash: str) -> TarkOperationClaim:
        deadline = time.monotonic() + CLAIM_WAIT_SECONDS
        while True:
            try:
                claimed = self.repository.claim_session_operation(
                    self.user,
                    str(session_id),
                    operation_id=operation_id,
                    operation_kind=operation_kind,
                    request_hash=request_hash,
                    lease_seconds=TURN_LEASE_SECONDS,
                    expected_mode=TARK_MODE,
                )
                return TarkOperationClaim(
                    operation_id=operation_id,
                    operation_kind=operation_kind,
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

    @contextmanager
    def heartbeat(self, session_id: str | int, operation_id: str, operation_kind: str, claim_token: str):
        lease_seconds = FINALIZATION_LEASE_SECONDS if operation_kind == FINALIZE_OPERATION_KIND else TURN_LEASE_SECONDS
        try:
            self.repository.renew_session_operation(
                self.user, str(session_id), operation_id,
                operation_kind=operation_kind, claim_token=claim_token,
                lease_seconds=lease_seconds,
            )
        except OperationConflict as exc:
            raise self._translate(exc) from exc
        interval = max(0.05, min(5.0, lease_seconds / 3.0))
        stopped = threading.Event()
        ownership_lost = threading.Event()

        def renew() -> None:
            while not stopped.wait(interval):
                try:
                    self.repository.renew_session_operation(
                        self.user, str(session_id), operation_id,
                        operation_kind=operation_kind, claim_token=claim_token,
                        lease_seconds=lease_seconds,
                    )
                except Exception:
                    ownership_lost.set()
                    return

        worker = threading.Thread(target=renew, daemon=True, name="tark-dynamodb-lease")
        worker.start()
        try:
            yield
            if ownership_lost.is_set():
                raise TarkPersistenceError("Tark operation ownership was lost.")
        finally:
            stopped.set()
            worker.join(timeout=max(1.0, interval * 2))

    def complete_operation(self, session_id: str | int, claim: TarkOperationClaim, data: Mapping[str, Any], turn_entries: Sequence[Mapping[str, Any]], response: Mapping[str, Any]) -> None:
        try:
            self.repository.complete_session_turn(
                self.user,
                str(session_id),
                claim.operation_id,
                request_hash=claim.request_hash,
                operation_kind=claim.operation_kind,
                claim_token=str(claim.claim_token),
                expected_state_version=claim.base_state_version,
                state=self._durable_data(data),
                turn_entries=turn_entries,
                response=response,
            )
        except (OperationConflict, StateConflict) as exc:
            raise self._translate(exc) from exc

    def release_operation(self, session_id: str | int, claim: TarkOperationClaim) -> None:
        try:
            self.repository.release_session_operation(
                self.user,
                str(session_id),
                claim.operation_id,
                operation_kind=claim.operation_kind,
                claim_token=str(claim.claim_token),
            )
        except OperationConflict:
            pass

    def persist_snapshot(self, session_id: str | int, data: Mapping[str, Any], transcript: Sequence[Mapping[str, Any]]) -> None:
        raise TarkPersistenceError("DynamoDB Tark mutations require a claimed operation.")

    def claim_finalization(self, session_id: str | int) -> TarkFinalizationClaim:
        snapshot = self.load(session_id)
        if snapshot.status == "abandoned":
            raise TarkPersistenceError("An abandoned Tark session cannot be completed.")
        if snapshot.status == "completed" and snapshot.report:
            return TarkFinalizationClaim(snapshot.version, snapshot.data, replay_response=snapshot.report)
        request_hash = bound_request_hash(FINALIZE_OPERATION_KIND, str(session_id))
        claim = self.claim_operation(
            session_id, FINALIZE_OPERATION_ID, FINALIZE_OPERATION_KIND, request_hash
        )
        if claim.is_replay:
            report = self.load(session_id).report
            if report is None:
                raise TarkPersistenceError("Tark finalization is incomplete; retry shortly.")
            return TarkFinalizationClaim(claim.base_state_version, claim.state, replay_response=report)
        return TarkFinalizationClaim(claim.base_state_version, claim.state, claim.claim_token)

    def checkpoint_finalization(self, session_id: str | int, claim: TarkFinalizationClaim, data: Mapping[str, Any]) -> None:
        try:
            self.repository.checkpoint_session_operation(
                self.user,
                str(session_id),
                operation_kind=FINALIZE_OPERATION_KIND,
                claim_token=str(claim.claim_token),
                expected_state_version=claim.base_state_version,
                state=self._durable_data(data),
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

    def finalize(self, session_id: str | int, claim: TarkFinalizationClaim, data: Mapping[str, Any], transcript: Sequence[Mapping[str, Any]], report: Mapping[str, Any]) -> dict[str, Any]:
        metrics = dict(data.get("metrics") or {})
        entries = [dict(entry) for entry in transcript]
        if not has_meaningful_participant_evidence(entries) or not has_sufficient_participant_substance(
            entries, float(metrics.get("duration_seconds") or 0.0)
        ):
            raise TarkPersistenceError(
                f"Please speak for a little longer — at least {MIN_PARTICIPANT_WORDS} words or "
                f"{int(MIN_PARTICIPANT_SPEAKING_SECONDS)} seconds are needed."
            )
        mode_progress = self.repository.get_progress(self.user, scope="mode", mode=TARK_MODE, consistent=True)
        overall_progress = self.repository.get_progress(self.user, scope="overall", consistent=True)
        score = float(report["overall_score"])
        progress = [
            ProgressProjection(
                scope="mode", mode=TARK_MODE,
                expected_version=int((mode_progress or {}).get("version") or 0),
                values={**self._progress_values(mode_progress, score), "category_scores": dict(report.get("category_scores") or {})},
            ),
            ProgressProjection(
                scope="overall",
                expected_version=int((overall_progress or {}).get("version") or 0),
                values=self._progress_values(overall_progress, score),
            ),
        ]
        profile = self.repository.ensure_profile(self.user)
        weaknesses = list(profile.get("weaknesses") or [])
        for action in report.get("top_actions") or []:
            tagged = f"[{TARK_MODE}] {action}"
            if tagged not in weaknesses:
                weaknesses.append(tagged)
        final_state = self._durable_data(data)
        final_state["finalization_status"] = "completed"
        final_state["finalization_payload"] = None
        try:
            result = self.repository.finalize_claimed_session(
                self.user,
                str(session_id),
                operation_id=FINALIZE_OPERATION_ID,
                operation_kind=FINALIZE_OPERATION_KIND,
                claim_token=str(claim.claim_token),
                expected_state_version=claim.base_state_version,
                state=final_state,
                report=report,
                progress=progress,
                profile_values={"weaknesses": weaknesses[-15:]},
            )
        except (FinalizationConflict, OperationConflict, StateConflict) as exc:
            raise self._translate(exc) from exc
        return dict(result.report.get("report") or {})

    def release_finalization(self, session_id: str | int, claim_token: str) -> None:
        claim = TarkOperationClaim(
            FINALIZE_OPERATION_ID, FINALIZE_OPERATION_KIND,
            bound_request_hash(FINALIZE_OPERATION_KIND, str(session_id)),
            0, {}, claim_token,
        )
        self.release_operation(session_id, claim)

    def abandon(self, session_id: str | int, data: Mapping[str, Any], transcript: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        snapshot = self.load(session_id)
        try:
            self.repository.abandon_session(
                self.user,
                str(session_id),
                expected_state_version=snapshot.version,
                state=self._durable_data(data),
                expected_mode=TARK_MODE,
            )
        except (OperationConflict, SessionConflict, StateConflict) as exc:
            raise self._translate(exc) from exc
        return {"session_id": str(session_id), "status": "abandoned", "report": None}


def get_tark_persistence(request: Request):
    """Resolve owner-scoped Tark persistence without opening SQLite in DynamoDB mode."""
    from fastapi import HTTPException

    from app.config import settings
    from app.dynamodb_dependencies import get_current_user

    user = get_current_user(request)
    backend = settings.persistence_backend.strip().lower()
    if backend == "dynamodb":
        repository = getattr(request.app.state, "dynamodb_repository", None)
        if not isinstance(repository, DynamoDBRepository):
            raise HTTPException(status_code=503, detail="Persistence service unavailable.")
        yield DynamoDBTarkPersistence(repository, user)
        return
    if backend == "sqlite" and settings.is_development:
        from app.database import SessionLocal, require_local_sqlite

        require_local_sqlite()
        db = SessionLocal()
        try:
            yield SQLTarkPersistence(db)
        finally:
            db.close()
        return
    raise HTTPException(status_code=503, detail="Persistence service unavailable.")
