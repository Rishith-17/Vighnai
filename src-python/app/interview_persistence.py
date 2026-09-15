"""Persistence boundary for the Mulaqat adaptive interview state machine."""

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

from app.adaptive_interview_store import (
    AdaptiveOperationConflict,
    abandon_interview,
    claim_finalization,
    claim_turn,
    checkpoint_finalization,
    complete_turn,
    finalize_interview,
    get_completed_turn_replay,
    hash_access_token,
    operation_lease_heartbeat,
    release_finalization,
    release_turn,
    verify_access_token,
)
from app.auth import UserContext
from app.dynamodb_repository import (
    DynamoDBRepository,
    FinalizationConflict,
    OperationConflict,
    ProgressProjection,
    SessionConflict,
    SessionOperationClaim,
    StateConflict,
)
from app.repositories import (
    AdaptiveInterviewStateRepository,
    DocumentArtifactRepository,
    ProfileRepository,
    SessionRepository,
    StrictReportRepository,
)

TURN_LEASE_SECONDS = 300
FINALIZATION_LEASE_SECONDS = 300
CLAIM_WAIT_SECONDS = 30.0
CLAIM_POLL_SECONDS = 0.05


class InterviewPersistenceError(ValueError):
    """A durable Mulaqat resource or transition is unavailable."""


@dataclass(frozen=True, slots=True)
class InterviewSnapshot:
    session_id: str | int
    status: str
    version: int
    data: dict[str, Any]
    transcript: list[dict[str, Any]]
    report: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class InterviewTurnClaim:
    base_state_version: int
    state: dict[str, Any]
    claim_token: str | None = None
    replay_response: dict[str, Any] | None = None

    @property
    def is_replay(self) -> bool:
        return self.replay_response is not None


@dataclass(frozen=True, slots=True)
class InterviewFinalizationClaim:
    base_state_version: int
    state: dict[str, Any]
    claim_token: str | None = None
    replay_response: dict[str, Any] | None = None

    @property
    def is_replay(self) -> bool:
        return self.replay_response is not None


class InterviewPersistence(Protocol):
    scorer_db: DBSession | None

    def create(self, *, title: str, difficulty: int, resume_artifact_id: Any, data: Mapping[str, Any]) -> str | int: ...
    def load(self, session_id: str | int) -> InterviewSnapshot: ...
    def verify_capability(self, session_id: str | int, token: str) -> bool: ...
    def profile_context(self) -> dict[str, Any]: ...
    def resume_context(self, artifact_id: Any) -> str: ...
    def completed_turn_replay(self, session_id: str | int, operation_id: str, request_hash: str) -> dict[str, Any] | None: ...
    def claim_turn(self, session_id: str | int, operation_id: str, request_hash: str) -> InterviewTurnClaim: ...
    def heartbeat(self, session_id: str | int, operation_id: str, operation_kind: str, claim_token: str) -> Iterator[None]: ...
    def complete_turn(self, session_id: str | int, operation_id: str, request_hash: str, claim: InterviewTurnClaim, data: Mapping[str, Any], turn_entries: Sequence[Mapping[str, Any]], response: Mapping[str, Any]) -> None: ...
    def release_turn(self, session_id: str | int, operation_id: str, claim_token: str) -> None: ...
    def claim_finalization(self, session_id: str | int) -> InterviewFinalizationClaim: ...
    def checkpoint_finalization(self, session_id: str | int, claim: InterviewFinalizationClaim, data: Mapping[str, Any]) -> None: ...
    def finalize(self, session_id: str | int, claim: InterviewFinalizationClaim, data: Mapping[str, Any], report: Mapping[str, Any]) -> dict[str, Any]: ...
    def release_finalization(self, session_id: str | int, claim_token: str) -> None: ...
    def abandon(self, session_id: str | int, data: Mapping[str, Any], transcript: Sequence[Mapping[str, Any]]) -> dict[str, Any]: ...


class SQLInterviewPersistence:
    """Compatibility adapter retaining the existing SQLite behavior in local tests."""

    def __init__(self, db: DBSession) -> None:
        self.db = db
        self.scorer_db: DBSession | None = db

    def create(self, *, title: str, difficulty: int, resume_artifact_id: Any, data: Mapping[str, Any]) -> int:
        session, _state = AdaptiveInterviewStateRepository.create_with_session(
            self.db,
            topic=title,
            difficulty_level=difficulty,
            resume_artifact_id=resume_artifact_id,
            **dict(data),
        )
        return int(session.id)

    def load(self, session_id: str | int) -> InterviewSnapshot:
        try:
            sid = int(session_id)
        except (TypeError, ValueError) as exc:
            raise InterviewPersistenceError("Interview session not found.") from exc
        session = SessionRepository.get(self.db, sid)
        state = AdaptiveInterviewStateRepository.get(self.db, sid)
        if not session or session.session_type != "interview" or not state:
            raise InterviewPersistenceError("Interview session not found.")
        report = dict(state.final_report) if state.final_report else None
        existing_report = None
        existing = StrictReportRepository.get_by_session(self.db, sid)
        if existing and existing.mode == "interview":
            existing_report = {
                "session_id": sid,
                "mode": existing.mode,
                "overall_score": existing.overall_score,
                "category_scores": dict(existing.category_scores or {}),
                "top_actions": list(existing.top_actions or []),
                "strengths": list(existing.strengths or []),
                "confidence_note": existing.confidence_note,
                "summary": existing.summary,
                "metrics": dict(state.metrics or {}),
            }
        data = {
            "schema_version": int(state.schema_version),
            "access_token_hash": state.access_token_hash,
            "config": dict(state.config or {}),
            "blueprint": dict(state.blueprint or {}),
            "orchestrator_state": dict(state.orchestrator_state or {}),
            "evidence": dict(state.evidence or {}),
            "usage": dict(state.usage or {}),
            "turn_responses": dict(state.turn_responses or {}),
            "metrics": dict(state.metrics or {}),
            "finalization_status": state.finalization_status,
            "finalization_payload": dict(state.finalization_payload or {}) if state.finalization_payload else None,
            "existing_report": existing_report,
        }
        return InterviewSnapshot(
            session_id=sid,
            status=str(session.status),
            version=int(state.state_version or 0),
            data=data,
            transcript=list(state.transcript or session.transcript or []),
            report=report,
        )

    def verify_capability(self, session_id: str | int, token: str) -> bool:
        return verify_access_token(self.db, int(session_id), token)

    def profile_context(self) -> dict[str, Any]:
        profile = ProfileRepository.ensure_exists(self.db)
        return {
            "name": profile.name,
            "target_role": profile.target_role,
            "education": profile.education,
            "interview_weaknesses": list(profile.interview_weaknesses or []),
        }

    def resume_context(self, artifact_id: Any) -> str:
        if not artifact_id:
            return ""
        artifact = DocumentArtifactRepository.get(self.db, int(artifact_id))
        if not artifact or artifact.doc_type != "resume":
            raise ValueError("resume_artifact_id must reference an uploaded resume.")
        text = str((artifact.parsed_content or {}).get("full_text") or "").strip()
        if not text:
            raise ValueError("The selected resume has no extractable text.")
        return text[:5000]

    def completed_turn_replay(self, session_id: str | int, operation_id: str, request_hash: str) -> dict[str, Any] | None:
        try:
            return get_completed_turn_replay(self.db, int(session_id), operation_id, request_hash)
        except AdaptiveOperationConflict as exc:
            raise InterviewPersistenceError(str(exc)) from exc

    def claim_turn(self, session_id: str | int, operation_id: str, request_hash: str) -> InterviewTurnClaim:
        try:
            claim = claim_turn(self.db, int(session_id), operation_id, request_hash)
            snapshot = self.load(session_id)
            return InterviewTurnClaim(
                base_state_version=int(claim.base_state_version or snapshot.version),
                state=snapshot.data,
                claim_token=claim.claim_token,
                replay_response=claim.replay_response,
            )
        except AdaptiveOperationConflict as exc:
            raise InterviewPersistenceError(str(exc)) from exc

    @contextmanager
    def heartbeat(self, session_id: str | int, operation_id: str, operation_kind: str, claim_token: str):
        with operation_lease_heartbeat(
            self.db,
            int(session_id),
            claim_token,
            operation_kind,
            operation_id if operation_kind == "turn" else None,
        ):
            yield

    def complete_turn(self, session_id: str | int, operation_id: str, request_hash: str, claim: InterviewTurnClaim, data: Mapping[str, Any], turn_entries: Sequence[Mapping[str, Any]], response: Mapping[str, Any]) -> None:
        try:
            complete_turn(
                self.db,
                session_id=int(session_id),
                client_turn_id=operation_id,
                claim_token=str(claim.claim_token),
                base_state_version=claim.base_state_version,
                orchestrator_state=dict(data["orchestrator_state"]),
                evidence=dict(data["evidence"]),
                usage=dict(data["usage"]),
                metrics=dict(data["metrics"]),
                transcript=list(data["transcript"]),
                response=dict(response),
            )
        except AdaptiveOperationConflict as exc:
            raise InterviewPersistenceError(str(exc)) from exc

    def release_turn(self, session_id: str | int, operation_id: str, claim_token: str) -> None:
        release_turn(self.db, int(session_id), operation_id, claim_token)

    def claim_finalization(self, session_id: str | int) -> InterviewFinalizationClaim:
        try:
            claim = claim_finalization(self.db, int(session_id))
            snapshot = self.load(session_id)
            return InterviewFinalizationClaim(
                base_state_version=snapshot.version,
                state=snapshot.data,
                claim_token=claim.claim_token,
                replay_response=claim.replay_response,
            )
        except AdaptiveOperationConflict as exc:
            raise InterviewPersistenceError(str(exc)) from exc

    def checkpoint_finalization(self, session_id: str | int, claim: InterviewFinalizationClaim, data: Mapping[str, Any]) -> None:
        checkpoint_finalization(
            self.db,
            session_id=int(session_id),
            claim_token=str(claim.claim_token),
            payload=dict(data["finalization_payload"]),
            usage=dict(data["usage"]),
        )

    def finalize(self, session_id: str | int, claim: InterviewFinalizationClaim, data: Mapping[str, Any], report: Mapping[str, Any]) -> dict[str, Any]:
        return finalize_interview(
            self.db,
            session_id=int(session_id),
            claim_token=str(claim.claim_token),
            payload=dict(report),
            usage=dict(data["usage"]),
            metrics=dict(data["metrics"]),
            transcript=list(data["transcript"]),
        )

    def release_finalization(self, session_id: str | int, claim_token: str) -> None:
        release_finalization(self.db, int(session_id), claim_token)

    def abandon(self, session_id: str | int, data: Mapping[str, Any], transcript: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        try:
            return abandon_interview(self.db, int(session_id), list(transcript))
        except AdaptiveOperationConflict as exc:
            raise InterviewPersistenceError(str(exc)) from exc


class DynamoDBInterviewPersistence:
    """Owner-scoped, stateless Mulaqat persistence backed by DynamoDB."""

    def __init__(self, repository: DynamoDBRepository, user: UserContext) -> None:
        self.repository = repository
        self.user = user
        self.scorer_db: DBSession | None = None

    @staticmethod
    def _translate(exc: Exception) -> InterviewPersistenceError:
        message = str(exc)
        replacements = {
            "Session does not exist in this owner partition.": "Interview session not found.",
            "Session is not active.": "Interview is not active.",
            "Session mode does not match expected mode.": "Interview session not found.",
            "Operation ID was already used for a different request.": "client_turn_id was already used for a different candidate answer.",
            "Another session operation is still processing.": "Another interview operation is still processing; retry shortly.",
            "Operation is already in progress.": "Another interview operation is still processing; retry shortly.",
        }
        return InterviewPersistenceError(replacements.get(message, message))

    def create(self, *, title: str, difficulty: int, resume_artifact_id: Any, data: Mapping[str, Any]) -> str:
        if resume_artifact_id:
            # Validate ownership before creating the session so an unknown or
            # cross-owner artifact can never seed an interview.
            self.resume_context(resume_artifact_id)
        self.repository.ensure_profile(self.user)
        durable = dict(data)
        transcript = list(durable.pop("transcript", []))
        durable["opening_transcript"] = transcript
        created = self.repository.create_session(
            self.user,
            mode="interview",
            title=title,
            metadata={"difficulty_level": difficulty},
            initial_state=durable,
        )
        return created.session_id

    def load(self, session_id: str | int) -> InterviewSnapshot:
        sid = str(session_id)
        meta = self.repository.get_session_meta(self.user, sid, consistent=True)
        state_record = self.repository.get_session_state(self.user, sid, consistent=True)
        if meta is None or state_record is None or meta.get("mode") != "interview":
            raise InterviewPersistenceError("Interview session not found.")
        data = dict(state_record.get("state") or {})
        transcript = list(data.get("opening_transcript") or [])
        cursor: str | None = None
        for _page in range(10):
            page = self.repository.list_session_turns(self.user, sid, limit=100, cursor=cursor)
            for turn in page.items:
                transcript.extend(dict(entry) for entry in turn.get("entries") or [])
            cursor = page.cursor
            if cursor is None:
                break
        if cursor is not None:
            raise InterviewPersistenceError("Interview transcript exceeds the supported turn count.")
        report_record = self.repository.get_report(self.user, sid, consistent=True)
        report = dict(report_record.get("report") or {}) if report_record else None
        return InterviewSnapshot(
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

    def profile_context(self) -> dict[str, Any]:
        profile = self.repository.ensure_profile(self.user)
        return {
            "name": profile.get("name"),
            "target_role": profile.get("target_role"),
            "education": profile.get("education"),
            "interview_weaknesses": list(profile.get("interview_weaknesses") or []),
        }

    def resume_context(self, artifact_id: Any) -> str:
        """Read resume text only from this owner's own uploaded artifact."""
        if not artifact_id:
            return ""
        from app.dynamodb_keys import InvalidDynamoKey

        try:
            record = self.repository.get_artifact(self.user, str(artifact_id), consistent=True)
        except InvalidDynamoKey:
            record = None
        if record is None or record.get("doc_type") != "resume_interview":
            raise ValueError("resume_artifact_id must reference an uploaded resume.")
        text = str((record.get("parsed_content") or {}).get("full_text") or "").strip()
        if not text:
            raise ValueError("The selected resume has no extractable text.")
        return text[:5000]

    def completed_turn_replay(self, session_id: str | int, operation_id: str, request_hash: str) -> dict[str, Any] | None:
        snapshot = self.load(session_id)
        if snapshot.status != "active":
            raise InterviewPersistenceError("Interview is not active.")
        try:
            return self.repository.replay_operation(
                self.user, str(session_id), operation_id, request_hash=request_hash
            )
        except OperationConflict as exc:
            raise self._translate(exc) from exc

    def _claim(self, session_id: str | int, operation_id: str, operation_kind: str, request_hash: str, lease_seconds: int) -> SessionOperationClaim:
        deadline = time.monotonic() + CLAIM_WAIT_SECONDS
        while True:
            try:
                return self.repository.claim_session_operation(
                    self.user,
                    str(session_id),
                    operation_id=operation_id,
                    operation_kind=operation_kind,
                    request_hash=request_hash,
                    lease_seconds=lease_seconds,
                    expected_mode="interview",
                )
            except OperationConflict as exc:
                if "different request" in str(exc):
                    raise self._translate(exc) from exc
                if time.monotonic() >= deadline:
                    raise self._translate(exc) from exc
                time.sleep(CLAIM_POLL_SECONDS)
            except (SessionConflict, StateConflict) as exc:
                raise self._translate(exc) from exc

    def claim_turn(self, session_id: str | int, operation_id: str, request_hash: str) -> InterviewTurnClaim:
        claim = self._claim(session_id, operation_id, "turn", request_hash, TURN_LEASE_SECONDS)
        return InterviewTurnClaim(
            base_state_version=claim.base_state_version,
            state=claim.state,
            claim_token=claim.claim_token,
            replay_response=claim.replay_response,
        )

    @contextmanager
    def heartbeat(self, session_id: str | int, operation_id: str, operation_kind: str, claim_token: str):
        lease_seconds = TURN_LEASE_SECONDS if operation_kind == "turn" else FINALIZATION_LEASE_SECONDS
        try:
            self.repository.renew_session_operation(
                self.user,
                str(session_id),
                operation_id,
                operation_kind=operation_kind,
                claim_token=claim_token,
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
                        self.user,
                        str(session_id),
                        operation_id,
                        operation_kind=operation_kind,
                        claim_token=claim_token,
                        lease_seconds=lease_seconds,
                    )
                except Exception:
                    ownership_lost.set()
                    return

        worker = threading.Thread(target=renew, daemon=True, name="mulaqat-dynamodb-lease")
        worker.start()
        try:
            yield
            if ownership_lost.is_set():
                raise InterviewPersistenceError("Interview operation ownership was lost.")
        finally:
            stopped.set()
            worker.join(timeout=max(1.0, interval * 2))

    @staticmethod
    def _durable_data(data: Mapping[str, Any]) -> dict[str, Any]:
        durable = dict(data)
        durable.pop("transcript", None)
        return durable

    def complete_turn(self, session_id: str | int, operation_id: str, request_hash: str, claim: InterviewTurnClaim, data: Mapping[str, Any], turn_entries: Sequence[Mapping[str, Any]], response: Mapping[str, Any]) -> None:
        try:
            self.repository.complete_session_turn(
                self.user,
                str(session_id),
                operation_id,
                request_hash=request_hash,
                operation_kind="turn",
                claim_token=str(claim.claim_token),
                expected_state_version=claim.base_state_version,
                state=self._durable_data(data),
                turn_entries=turn_entries,
                response=response,
            )
        except (OperationConflict, StateConflict) as exc:
            raise self._translate(exc) from exc

    def release_turn(self, session_id: str | int, operation_id: str, claim_token: str) -> None:
        try:
            self.repository.release_session_operation(
                self.user,
                str(session_id),
                operation_id,
                operation_kind="turn",
                claim_token=claim_token,
            )
        except OperationConflict:
            pass

    def claim_finalization(self, session_id: str | int) -> InterviewFinalizationClaim:
        snapshot = self.load(session_id)
        if snapshot.status == "abandoned":
            raise InterviewPersistenceError("An abandoned interview cannot be completed.")
        if snapshot.status == "completed" and snapshot.report:
            return InterviewFinalizationClaim(
                base_state_version=snapshot.version,
                state=snapshot.data,
                replay_response=snapshot.report,
            )
        claim = self._claim(
            session_id,
            "finalize",
            "finalize",
            hashlib.sha256(f"mulaqat-finalize-v1:{session_id}".encode()).hexdigest(),
            FINALIZATION_LEASE_SECONDS,
        )
        if claim.is_replay:
            replay = self.load(session_id).report
            if replay is None:
                raise InterviewPersistenceError("Interview finalization is incomplete; retry shortly.")
            return InterviewFinalizationClaim(
                base_state_version=claim.base_state_version,
                state=claim.state,
                replay_response=replay,
            )
        return InterviewFinalizationClaim(
            base_state_version=claim.base_state_version,
            state=claim.state,
            claim_token=claim.claim_token,
        )

    def checkpoint_finalization(self, session_id: str | int, claim: InterviewFinalizationClaim, data: Mapping[str, Any]) -> None:
        try:
            self.repository.checkpoint_session_operation(
                self.user,
                str(session_id),
                operation_kind="finalize",
                claim_token=str(claim.claim_token),
                expected_state_version=claim.base_state_version,
                state=self._durable_data(data),
            )
        except OperationConflict as exc:
            raise self._translate(exc) from exc

    @staticmethod
    def _progress_values(current: Mapping[str, Any] | None, score: float) -> dict[str, Any]:
        previous_count = int((current or {}).get("completed_sessions") or 0)
        previous_average = float((current or {}).get("average_score") or 0)
        next_count = previous_count + 1
        average = ((previous_average * previous_count) + float(score)) / next_count
        return {
            "completed_sessions": next_count,
            "average_score": round(average, 2),
            "latest_score": score,
            "previous_score": (current or {}).get("latest_score"),
        }

    def finalize(self, session_id: str | int, claim: InterviewFinalizationClaim, data: Mapping[str, Any], report: Mapping[str, Any]) -> dict[str, Any]:
        mode_progress = self.repository.get_progress(
            self.user, scope="mode", mode="interview", consistent=True
        )
        overall_progress = self.repository.get_progress(
            self.user, scope="overall", consistent=True
        )
        score = float(report["overall_score"])
        progress = [
            ProgressProjection(
                scope="mode",
                mode="interview",
                expected_version=int((mode_progress or {}).get("version") or 0),
                values={
                    **self._progress_values(mode_progress, score),
                    "category_scores": dict(report.get("category_scores") or {}),
                },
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
            tagged = f"[interview] {action}"
            if tagged not in weaknesses:
                weaknesses.append(tagged)
        final_state = self._durable_data(data)
        final_state["finalization_status"] = "completed"
        final_state["finalization_payload"] = None
        try:
            result = self.repository.finalize_claimed_session(
                self.user,
                str(session_id),
                operation_id="finalize",
                operation_kind="finalize",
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
        try:
            self.repository.release_session_operation(
                self.user,
                str(session_id),
                "finalize",
                operation_kind="finalize",
                claim_token=claim_token,
            )
        except OperationConflict:
            pass

    def abandon(self, session_id: str | int, data: Mapping[str, Any], transcript: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        snapshot = self.load(session_id)
        try:
            self.repository.abandon_session(
                self.user,
                str(session_id),
                expected_state_version=snapshot.version,
                state=self._durable_data(data),
                expected_mode="interview",
            )
        except (OperationConflict, SessionConflict, StateConflict) as exc:
            raise self._translate(exc) from exc
        return {"session_id": str(session_id), "status": "abandoned", "report": None}


def get_interview_persistence(request: Request):
    """Resolve owner-scoped Mulaqat persistence without opening SQLite in DynamoDB mode."""
    from fastapi import HTTPException

    from app.config import settings
    from app.dynamodb_dependencies import get_current_user

    user = get_current_user(request)
    backend = settings.persistence_backend.strip().lower()
    if backend == "dynamodb":
        repository = getattr(request.app.state, "dynamodb_repository", None)
        if not isinstance(repository, DynamoDBRepository):
            raise HTTPException(status_code=503, detail="Persistence service unavailable.")
        yield DynamoDBInterviewPersistence(repository, user)
        return
    if backend == "sqlite" and settings.is_development:
        from app.database import SessionLocal, require_local_sqlite

        require_local_sqlite()
        db = SessionLocal()
        try:
            yield SQLInterviewPersistence(db)
        finally:
            db.close()
        return
    raise HTTPException(status_code=503, detail="Persistence service unavailable.")
