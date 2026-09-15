"""Owner-scoped persistence for the cross-mode surfaces: profile, home, progress,
learning, and telemetry.

These surfaces previously read a single global SQLite profile row and global
aggregate tables, which made every authenticated caller observe and overwrite
one shared identity. Each operation here derives its partition from verified
request identity instead, so one owner can never read or mutate another's data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol

from fastapi import Request
from sqlalchemy.orm import Session as DBSession

from app.auth import UserContext
from app.dynamodb_repository import DynamoDBRepository, ProfileConflict

# Practice rubrics are intentionally not blended into one cross-mode score.
KNOWN_MODES = (
    "conversation",
    "interview",
    "confidence",
    "honsla_rehearsal",
    "presentation",
    "resume_interview",
    "fundamentals",
    "social",
    "project_defense",
)

PROFILE_TEXT_FIELDS = {
    "name": 120,
    "education": 300,
    "career_goal": 300,
    "target_role": 200,
    "current_english_level": 40,
}
PROFILE_LIST_FIELDS = {
    "main_goals": (10, 200),
    "interests": (20, 120),
    "interview_goals": (10, 200),
    "public_speaking_goals": (10, 200),
    "strengths": (15, 240),
    "weaknesses": (15, 240),
    "common_grammar_mistakes": (15, 240),
    "frequent_filler_words": (25, 60),
    "interview_weaknesses": (15, 240),
}
MAX_PRACTICE_MINUTES = 240
MAX_RECENT_SESSIONS = 20
MAX_PROGRESS_REPORTS = 30


class OwnerPersistenceError(ValueError):
    """An owner-scoped shared surface could not complete safely."""


@dataclass(frozen=True, slots=True)
class OwnerProfile:
    values: dict[str, Any] = field(default_factory=dict)
    version: int = 0


def _bounded_text(value: Any, maximum: int) -> str:
    return str(value or "").strip()[:maximum]


def _bounded_list(value: Any, count: int, length: int) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    seen: list[str] = []
    for item in value:
        text = _bounded_text(item, length)
        if text and text not in seen:
            seen.append(text)
        if len(seen) >= count:
            break
    return seen


def sanitize_profile_patch(patch: Mapping[str, Any]) -> dict[str, Any]:
    """Accept only known, bounded profile fields; never repository-owned keys."""
    clean: dict[str, Any] = {}
    for field_name, limit in PROFILE_TEXT_FIELDS.items():
        if field_name in patch and patch[field_name] is not None:
            clean[field_name] = _bounded_text(patch[field_name], limit)
    for field_name, (count, length) in PROFILE_LIST_FIELDS.items():
        if field_name in patch and patch[field_name] is not None:
            clean[field_name] = _bounded_list(patch[field_name], count, length)
    if patch.get("preferred_practice_duration") is not None:
        try:
            minutes = int(patch["preferred_practice_duration"])
        except (TypeError, ValueError) as exc:
            raise OwnerPersistenceError("preferred_practice_duration must be a whole number.") from exc
        clean["preferred_practice_duration"] = max(1, min(MAX_PRACTICE_MINUTES, minutes))
    if patch.get("onboarding_completed") is not None:
        clean["onboarding_completed"] = bool(patch["onboarding_completed"])
    return clean


class OwnerPersistence(Protocol):
    """Cross-mode owner surface. Implementations must be owner-scoped."""

    coach_db: DBSession | None

    def get_profile(self) -> OwnerProfile: ...
    def update_profile(self, patch: Mapping[str, Any]) -> dict[str, Any]: ...
    def recent_sessions(self, limit: int = 3) -> list[dict[str, Any]]: ...
    def completed_session_counts(self) -> dict[str, int]: ...
    def mode_progress(self) -> dict[str, dict[str, Any]]: ...
    def recent_reports(self, limit: int = 10, mode: str | None = None) -> list[dict[str, Any]]: ...
    def recurring_mistakes(self, min_frequency: int = 2, limit: int = 5) -> list[dict[str, Any]]: ...
    def learning_observations(self, limit: int = 10) -> list[dict[str, Any]]: ...
    def latest_skill_scores(self) -> dict[str, float]: ...
    def record_event(self, values: Mapping[str, Any]) -> None: ...
    def record_mistake(self, *, signature: str, values: Mapping[str, Any]) -> None: ...
    def save_artifact(self, *, doc_type: str, filename: str, parsed_content: Mapping[str, Any]) -> str | int: ...
    def get_artifact(self, artifact_id: str | int, doc_type: str) -> dict[str, Any] | None: ...


class SQLOwnerPersistence:
    """Development-only adapter over the legacy single-profile SQLite schema."""

    def __init__(self, db: DBSession) -> None:
        self.db = db
        self.coach_db: DBSession | None = db

    def get_profile(self) -> OwnerProfile:
        from app.repositories import ProfileRepository

        profile = ProfileRepository.ensure_exists(self.db)
        values = {
            name: getattr(profile, name, None)
            for name in (*PROFILE_TEXT_FIELDS, *PROFILE_LIST_FIELDS)
        }
        values["preferred_practice_duration"] = profile.preferred_practice_duration
        values["onboarding_completed"] = bool(profile.onboarding_completed)
        return OwnerProfile(values=values, version=0)

    def update_profile(self, patch: Mapping[str, Any]) -> dict[str, Any]:
        from app.repositories import ProfileRepository

        clean = sanitize_profile_patch(patch)
        if clean:
            ProfileRepository.update(self.db, **clean)
        return clean

    def recent_sessions(self, limit: int = 3) -> list[dict[str, Any]]:
        from app.repositories import SessionRepository

        bounded = max(1, min(MAX_RECENT_SESSIONS, limit))
        return [
            {
                "id": session.id,
                "type": session.session_type,
                "topic": session.topic,
                "duration_seconds": session.duration_seconds,
                "status": session.status,
                "created_at": session.created_at.isoformat() if session.created_at else None,
            }
            for session in SessionRepository.get_recent(self.db, limit=bounded)
        ]

    def completed_session_counts(self) -> dict[str, int]:
        from app.repositories import SessionRepository

        counts = SessionRepository.get_completed_counts(self.db)
        result = {mode: counts.get(mode, 0) for mode in KNOWN_MODES}
        result["total"] = sum(result.values())
        return result

    def mode_progress(self) -> dict[str, dict[str, Any]]:
        from collections import defaultdict

        from app.repositories import StrictReportRepository

        reports = StrictReportRepository.get_recent_completed(self.db, limit=100)
        by_mode: dict[str, list] = defaultdict(list)
        for report in reversed(reports):
            by_mode[report.mode].append(report)
        progress: dict[str, dict[str, Any]] = {}
        for mode, mode_reports in by_mode.items():
            latest = mode_reports[-1]
            previous = mode_reports[-2] if len(mode_reports) > 1 else None
            progress[mode] = {
                "latest_score": latest.overall_score,
                "previous_score": previous.overall_score if previous else None,
                "sample_size": len(mode_reports),
                "last_assessed_at": latest.created_at.isoformat() if latest.created_at else None,
            }
        return progress

    def recent_reports(self, limit: int = 10, mode: str | None = None) -> list[dict[str, Any]]:
        from app.repositories import StrictReportRepository

        bounded = max(1, min(MAX_PROGRESS_REPORTS, limit))
        if mode is None:
            reports = StrictReportRepository.get_recent_completed(self.db, limit=bounded)
        else:
            reports = StrictReportRepository.get_recent_completed_by_mode(self.db, mode, bounded)
        return [
            {
                "session_id": report.session_id,
                "mode": report.mode,
                "overall_score": report.overall_score,
                "category_scores": report.category_scores or {},
                "top_actions": report.top_actions or [],
                "strengths": report.strengths or [],
                "created_at": report.created_at.isoformat() if report.created_at else None,
            }
            for report in reports
        ]

    def recurring_mistakes(self, min_frequency: int = 2, limit: int = 5) -> list[dict[str, Any]]:
        from app.repositories import MistakeRepository

        return [
            {
                "text": mistake.original_text,
                "correction": mistake.correction,
                "frequency": mistake.frequency,
                "category": mistake.category,
            }
            for mistake in MistakeRepository.get_recurring(
                self.db, min_frequency=min_frequency, limit=limit
            )
        ]

    def learning_observations(self, limit: int = 10) -> list[dict[str, Any]]:
        from app.repositories import CoachingMemoryRepository

        memories = CoachingMemoryRepository.get_all(self.db)
        return [{"key": memory.key, "value": memory.value} for memory in memories[:limit]]

    def latest_skill_scores(self) -> dict[str, float]:
        from app.repositories import SkillScoreRepository

        return {score.skill_name: score.score for score in SkillScoreRepository.get_all_latest(self.db)}

    def record_event(self, values: Mapping[str, Any]) -> None:
        from app.models import ProductEvent

        self.db.add(ProductEvent(**dict(values)))
        self.db.commit()

    def save_artifact(self, *, doc_type: str, filename: str, parsed_content: Mapping[str, Any]) -> int:
        from app.repositories import DocumentArtifactRepository

        artifact = DocumentArtifactRepository.create(
            self.db, doc_type=doc_type, filename=filename, parsed_content=dict(parsed_content),
        )
        return int(artifact.id)

    def get_artifact(self, artifact_id: str | int, doc_type: str) -> dict[str, Any] | None:
        from app.repositories import DocumentArtifactRepository

        try:
            record = DocumentArtifactRepository.get(self.db, int(artifact_id))
        except (TypeError, ValueError):
            return None
        if record is None or record.doc_type != doc_type:
            return None
        return {
            "artifact_id": record.id,
            "doc_type": record.doc_type,
            "filename": record.filename,
            "parsed_content": dict(record.parsed_content or {}),
        }

    def record_mistake(self, *, signature: str, values: Mapping[str, Any]) -> None:
        from app.repositories import MistakeRepository

        patch = dict(values)
        MistakeRepository.add_or_increment(
            self.db,
            original_text=str(patch.get("original_text") or signature),
            correction=str(patch.get("correction") or ""),
            explanation=str(patch.get("explanation") or ""),
            category=str(patch.get("category") or "grammar"),
        )


class DynamoDBOwnerPersistence:
    """Owner-scoped adapter; every read and write derives its own partition."""

    def __init__(self, repository: DynamoDBRepository, user: UserContext) -> None:
        self.repository = repository
        self.user = user
        self.coach_db: DBSession | None = None

    def get_profile(self) -> OwnerProfile:
        record = self.repository.ensure_profile(self.user)
        values = {name: record.get(name) for name in (*PROFILE_TEXT_FIELDS, *PROFILE_LIST_FIELDS)}
        values["preferred_practice_duration"] = record.get("preferred_practice_duration")
        values["onboarding_completed"] = bool(record.get("onboarding_completed"))
        return OwnerProfile(values=values, version=int(record.get("version") or 0))

    def update_profile(self, patch: Mapping[str, Any]) -> dict[str, Any]:
        clean = sanitize_profile_patch(patch)
        if not clean:
            return {}
        current = self.repository.ensure_profile(self.user)
        try:
            self.repository.update_profile(
                self.user,
                expected_version=int(current.get("version") or 0),
                values=clean,
            )
        except ProfileConflict as exc:
            raise OwnerPersistenceError(
                "Your profile changed in another tab. Reload and try again."
            ) from exc
        return clean

    def _sessions(self, limit: int) -> list[dict[str, Any]]:
        bounded = max(1, min(MAX_RECENT_SESSIONS, limit))
        return [dict(item) for item in self.repository.list_sessions(self.user, limit=bounded).items]

    def recent_sessions(self, limit: int = 3) -> list[dict[str, Any]]:
        return [
            {
                "id": item.get("session_id"),
                "type": item.get("mode"),
                "topic": item.get("title", ""),
                "duration_seconds": int(item.get("duration_seconds") or 0),
                "status": item.get("status"),
                "created_at": item.get("created_at"),
            }
            for item in self._sessions(limit)
        ]

    def completed_session_counts(self) -> dict[str, int]:
        cards = {
            str(card.get("mode")): card
            for card in self.repository.list_progress(self.user).items
            if card.get("mode")
        }
        result = {
            mode: int((cards.get(mode) or {}).get("completed_sessions") or 0)
            for mode in KNOWN_MODES
        }
        result["total"] = sum(result.values())
        return result

    def mode_progress(self) -> dict[str, dict[str, Any]]:
        progress: dict[str, dict[str, Any]] = {}
        for card in self.repository.list_progress(self.user).items:
            mode = card.get("mode")
            if not mode or card.get("latest_score") is None:
                continue
            progress[str(mode)] = {
                "latest_score": card.get("latest_score"),
                "previous_score": card.get("previous_score"),
                "sample_size": int(card.get("completed_sessions") or 0),
                "last_assessed_at": card.get("updated_at"),
            }
        return progress

    def recent_reports(self, limit: int = 10, mode: str | None = None) -> list[dict[str, Any]]:
        """Read bounded score summaries from the owner's session index.

        The index carries the exact fields progress views render, so this never
        fetches full reports or crosses an owner boundary.
        """
        bounded = max(1, min(MAX_PROGRESS_REPORTS, limit))
        collected: list[dict[str, Any]] = []
        cursor: str | None = None
        for _page in range(5):
            page = self.repository.list_sessions(self.user, limit=MAX_RECENT_SESSIONS, cursor=cursor)
            for item in page.items:
                if item.get("status") != "completed" or item.get("overall_score") is None:
                    continue
                if mode is not None and item.get("mode") != mode:
                    continue
                collected.append({
                    "session_id": item.get("session_id"),
                    "mode": item.get("mode"),
                    "overall_score": item.get("overall_score"),
                    "category_scores": dict(item.get("category_scores") or {}),
                    "top_actions": list(item.get("top_actions") or []),
                    "strengths": list(item.get("strengths") or []),
                    "created_at": item.get("created_at"),
                })
                if len(collected) >= bounded:
                    return collected
            cursor = page.cursor
            if cursor is None:
                break
        return collected

    def recurring_mistakes(self, min_frequency: int = 2, limit: int = 5) -> list[dict[str, Any]]:
        bounded = max(1, min(50, limit))
        mistakes = [
            item for item in self.repository.list_mistakes(self.user, status="open").items
            if int(item.get("frequency") or 0) >= min_frequency
        ]
        mistakes.sort(key=lambda item: int(item.get("frequency") or 0), reverse=True)
        return [
            {
                "text": item.get("original_text", ""),
                "correction": item.get("correction", ""),
                "frequency": int(item.get("frequency") or 0),
                "category": item.get("category", ""),
            }
            for item in mistakes[:bounded]
        ]

    def learning_observations(self, limit: int = 10) -> list[dict[str, Any]]:
        bounded = max(1, min(100, limit))
        return [
            {"key": item.get("name", ""), "value": item.get("value", "")}
            for item in self.repository.list_memory(self.user, limit=bounded).items
        ]

    def latest_skill_scores(self) -> dict[str, float]:
        """Expose the owner's per-mode scores on the shared 0-10 progress scale."""
        scores: dict[str, float] = {}
        for card in self.repository.list_progress(self.user).items:
            mode, latest = card.get("mode"), card.get("latest_score")
            if not mode or latest is None:
                continue
            scores[f"{mode}_overall"] = round(float(latest) / 10.0, 1)
        return scores

    def record_event(self, values: Mapping[str, Any]) -> None:
        # The product event contract version is distinct from the stored item's
        # own schema version, so it is recorded under its own field name.
        payload = dict(values)
        contract_version = payload.pop("schema_version", None)
        if contract_version is not None:
            payload["event_schema_version"] = contract_version
        self.repository.record_event(self.user, values=payload)

    def record_mistake(self, *, signature: str, values: Mapping[str, Any]) -> None:
        self.repository.record_mistake(self.user, signature=signature, values=dict(values))

    def save_artifact(self, *, doc_type: str, filename: str, parsed_content: Mapping[str, Any]) -> str:
        record = self.repository.put_artifact(
            self.user, doc_type=doc_type, filename=filename, parsed_content=parsed_content,
        )
        return str(record["artifact_id"])

    def get_artifact(self, artifact_id: str | int, doc_type: str) -> dict[str, Any] | None:
        """Read one of this owner's documents; another owner's ID simply misses."""
        from app.dynamodb_keys import InvalidDynamoKey

        try:
            record = self.repository.get_artifact(self.user, str(artifact_id), consistent=True)
        except InvalidDynamoKey:
            return None
        if record is None or record.get("doc_type") != doc_type:
            return None
        return {
            "artifact_id": record.get("artifact_id"),
            "doc_type": record.get("doc_type"),
            "filename": record.get("filename", ""),
            "parsed_content": dict(record.get("parsed_content") or {}),
        }


def get_owner_persistence(request: Request):
    """Resolve the owner surface without opening SQLite in DynamoDB mode."""
    from fastapi import HTTPException

    from app.config import settings
    from app.dynamodb_dependencies import get_current_user

    user = get_current_user(request)
    backend = settings.persistence_backend.strip().lower()
    if backend == "dynamodb":
        repository = getattr(request.app.state, "dynamodb_repository", None)
        if not isinstance(repository, DynamoDBRepository):
            raise HTTPException(status_code=503, detail="Persistence service unavailable.")
        yield DynamoDBOwnerPersistence(repository, user)
        return
    if backend == "sqlite" and settings.is_development:
        from app.database import SessionLocal, require_local_sqlite

        require_local_sqlite()
        db = SessionLocal()
        try:
            yield SQLOwnerPersistence(db)
        finally:
            db.close()
        return
    raise HTTPException(status_code=503, detail="Persistence service unavailable.")
