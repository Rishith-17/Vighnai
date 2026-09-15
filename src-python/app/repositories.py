"""
Repository layer providing CRUD operations for all models.
"""

from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session as DBSession
from sqlalchemy.exc import IntegrityError

from app.models import (
    UserProfile,
    Session,
    SessionSummary,
    SkillScore,
    Mistake,
    Vocabulary,
    CoachingMemory,
    DocumentArtifact,
    StrictReport,
    AdaptiveInterviewState,
)


class SessionEvidenceError(ValueError):
    """Raised when an attempt lacks meaningful participant evidence."""


# Minimum substance before a communication attempt can be scored/completed.
# A single "Hello" is not enough to judge communication — the participant must
# actually speak for a couple of minutes. Tuned to roughly 2+ minutes of genuine
# speaking (~120 wpm), which reliably rules out trivial start-then-exit attempts.
MIN_PARTICIPANT_WORDS = 220
MIN_PARTICIPANT_SPEAKING_SECONDS = 120.0


def participant_word_count(transcript: list | None) -> int:
    """Count Unicode-aware word tokens in meaningful participant turns only."""
    import re
    from app.audio_transcribe import is_meaningful_utterance

    total = 0
    for entry in (transcript or []):
        if not isinstance(entry, dict) or entry.get("role") != "user":
            continue
        text = str(entry.get("text") or "")
        if is_meaningful_utterance(text):
            total += len(re.findall(r"[^\W_]+(?:['’][^\W_]+)*", text, flags=re.UNICODE))
    return total


def meaningful_participant_turn_count(transcript: list | None) -> int:
    """Count meaningful participant entries, excluding assistant and STT noise."""
    from app.audio_transcribe import is_meaningful_utterance

    return sum(
        1
        for entry in (transcript or [])
        if isinstance(entry, dict)
        and entry.get("role") == "user"
        and is_meaningful_utterance(str(entry.get("text") or ""))
    )


def has_meaningful_participant_evidence(transcript: list | None) -> bool:
    """Return whether a transcript contains a real participant contribution.

    Assistant openings, empty strings, and punctuation-only STT noise are never
    evidence for a completed practice attempt.
    """
    from app.audio_transcribe import is_meaningful_utterance

    return any(
        isinstance(entry, dict)
        and entry.get("role") == "user"
        and is_meaningful_utterance(str(entry.get("text") or ""))
        for entry in (transcript or [])
    )


def has_sufficient_participant_substance(
    transcript: list | None, speaking_duration_seconds: float = 0.0
) -> bool:
    """Whether words or measured speaking duration support fair assessment.

    The duration alternative matches ``StrictScorer`` while the default keeps
    existing non-fundamentals callers on their prior word-only behavior.
    """
    if not has_meaningful_participant_evidence(transcript):
        return False
    return (
        participant_word_count(transcript) >= MIN_PARTICIPANT_WORDS
        or float(speaking_duration_seconds or 0.0) >= MIN_PARTICIPANT_SPEAKING_SECONDS
    )


def require_report_eligibility(
    transcript: list | None,
    speaking_duration_seconds: float = 0.0,
    minimum_turns: int = 1,
    required_phases: tuple | list = (),
) -> None:
    """Require participant-only evidence before scoring or completing a report."""
    meaningful_turns = meaningful_participant_turn_count(transcript)
    if meaningful_turns == 0:
        raise SessionEvidenceError(
            "A report needs meaningful participant speech. Record a substantive response and try again. "
            "No report was saved."
        )

    required_turns = max(1, int(minimum_turns or 1))
    if meaningful_turns < required_turns:
        raise SessionEvidenceError(
            f"Complete at least {required_turns} meaningful participant turns before requesting a report "
            f"({meaningful_turns} recorded). No report was saved."
        )

    required = tuple(str(phase) for phase in (required_phases or ()))
    if required:
        from app.audio_transcribe import is_meaningful_utterance

        observed = {
            str(entry.get("phase"))
            for entry in (transcript or [])
            if isinstance(entry, dict)
            and entry.get("role") == "user"
            and is_meaningful_utterance(str(entry.get("text") or ""))
        }
        missing = [phase for phase in required if phase not in observed]
        if missing:
            raise SessionEvidenceError(
                "Complete a meaningful response in every required phase before requesting a report. "
                f"Missing: {', '.join(missing)}. No report was saved."
            )

    if not has_sufficient_participant_substance(transcript, speaking_duration_seconds):
        raise SessionEvidenceError(
            f"Please speak for a little longer — at least {MIN_PARTICIPANT_WORDS} participant words "
            f"or {int(MIN_PARTICIPANT_SPEAKING_SECONDS)} measured seconds are needed to fairly "
            "assess your communication. No report was saved."
        )


# ──────────────────────────────────────────────
# User Profile
# ──────────────────────────────────────────────


class ProfileRepository:
    """CRUD for the single user profile."""

    @staticmethod
    def get(db: DBSession) -> Optional[UserProfile]:
        """Get the user profile (there's only one)."""
        return db.query(UserProfile).first()

    @staticmethod
    def create(db: DBSession, **kwargs) -> UserProfile:
        """Create the user profile."""
        profile = UserProfile(id=1, **kwargs)
        db.add(profile)
        db.commit()
        db.refresh(profile)
        return profile

    @staticmethod
    def update(db: DBSession, **kwargs) -> Optional[UserProfile]:
        """Update specific fields of the profile without overwriting others."""
        profile = db.query(UserProfile).first()
        if not profile:
            return None
        for key, value in kwargs.items():
            if hasattr(profile, key) and value is not None:
                setattr(profile, key, value)
        profile.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(profile)
        return profile

    @staticmethod
    def ensure_exists(db: DBSession) -> UserProfile:
        """Get profile or create an empty one."""
        profile = db.query(UserProfile).first()
        if not profile:
            profile = UserProfile(id=1)
            db.add(profile)
            db.commit()
            db.refresh(profile)
        return profile


# ──────────────────────────────────────────────
# Sessions
# ──────────────────────────────────────────────


class SessionRepository:
    """CRUD for practice sessions."""

    @staticmethod
    def create(db: DBSession, session_type: str, topic: str = "", difficulty_level: int = 3) -> Session:
        session = Session(
            session_type=session_type,
            topic=topic,
            difficulty_level=difficulty_level,
        )
        db.add(session)
        db.commit()
        db.refresh(session)
        return session

    @staticmethod
    def get(db: DBSession, session_id: int) -> Optional[Session]:
        return db.query(Session).filter(Session.id == session_id).first()

    @staticmethod
    def get_recent(db: DBSession, limit: int = 10) -> list[Session]:
        return (
            db.query(Session)
            .order_by(Session.created_at.desc())
            .limit(limit)
            .all()
        )

    @staticmethod
    def get_by_type(db: DBSession, session_type: str, limit: int = 10) -> list[Session]:
        return (
            db.query(Session)
            .filter(Session.session_type == session_type)
            .order_by(Session.created_at.desc())
            .limit(limit)
            .all()
        )

    @staticmethod
    def get_recent_completed(db: DBSession, limit: int = 20) -> list[Session]:
        """Return the most recent completed sessions only."""
        return (
            db.query(Session)
            .filter(Session.status == "completed", Session.progress_eligible.is_(True))
            .order_by(Session.created_at.desc(), Session.id.desc())
            .limit(limit)
            .all()
        )

    @staticmethod
    def get_completed_counts(db: DBSession) -> dict[str, int]:
        """Return lifetime completed-session counts grouped by practice mode."""
        from sqlalchemy import func

        rows = (
            db.query(Session.session_type, func.count(Session.id))
            .filter(Session.status == "completed", Session.progress_eligible.is_(True))
            .group_by(Session.session_type)
            .all()
        )
        return {session_type: count for session_type, count in rows}

    @staticmethod
    def complete(
        db: DBSession,
        session_id: int,
        transcript: list,
        speaking_duration_seconds: float = 0.0,
        minimum_turns: int = 1,
        required_phases: tuple | list = (),
    ) -> Optional[Session]:
        """Mark an active attempt complete only after meaningful user evidence exists."""
        session = db.query(Session).filter(Session.id == session_id).first()
        if not session:
            return None
        if session.status != "active":
            raise SessionEvidenceError("Only an active practice attempt can be completed. No report was saved.")
        require_report_eligibility(
            transcript,
            speaking_duration_seconds=speaking_duration_seconds,
            minimum_turns=minimum_turns,
            required_phases=required_phases,
        )
        session.status = "completed"
        session.progress_eligible = True
        session.end_time = datetime.utcnow()
        session.transcript = transcript
        if session.start_time:
            delta = session.end_time - session.start_time
            session.duration_seconds = int(delta.total_seconds())
        db.commit()
        db.refresh(session)
        return session

    @staticmethod
    def abandon(db: DBSession, session_id: int, transcript: Optional[list] = None) -> Optional[Session]:
        """Close an unfinished attempt without making it reportable or countable."""
        session = db.query(Session).filter(Session.id == session_id).first()
        if not session:
            return None
        if session.status == "active":
            session.status = "abandoned"
            session.end_time = datetime.utcnow()
            if transcript is not None:
                session.transcript = transcript
            if session.start_time:
                session.duration_seconds = int((session.end_time - session.start_time).total_seconds())
            db.commit()
            db.refresh(session)
        return session

    @staticmethod
    def update_transcript(db: DBSession, session_id: int, transcript: list) -> Optional[Session]:
        session = db.query(Session).filter(Session.id == session_id).first()
        if not session:
            return None
        session.transcript = transcript
        db.commit()
        db.refresh(session)
        return session


# ──────────────────────────────────────────────
# Session Summaries
# ──────────────────────────────────────────────


class SummaryRepository:
    """CRUD for session summaries/feedback."""

    @staticmethod
    def create(db: DBSession, session_id: int, **kwargs) -> SessionSummary:
        summary = SessionSummary(session_id=session_id, **kwargs)
        db.add(summary)
        db.commit()
        db.refresh(summary)
        return summary

    @staticmethod
    def get_by_session(db: DBSession, session_id: int) -> Optional[SessionSummary]:
        return (
            db.query(SessionSummary)
            .filter(SessionSummary.session_id == session_id)
            .first()
        )

    @staticmethod
    def get_recent(db: DBSession, limit: int = 5) -> list[SessionSummary]:
        return (
            db.query(SessionSummary)
            .order_by(SessionSummary.created_at.desc())
            .limit(limit)
            .all()
        )
    @staticmethod
    def get_recent_completed(db: DBSession, limit: int = 5) -> list[SessionSummary]:
        """Return summaries belonging to completed sessions only."""
        return (
            db.query(SessionSummary)
            .join(Session, SessionSummary.session_id == Session.id)
            .filter(Session.status == "completed", Session.progress_eligible.is_(True))
            .order_by(SessionSummary.created_at.desc())
            .limit(limit)
            .all()
        )
# ──────────────────────────────────────────────
# Skill Scores
# ──────────────────────────────────────────────


class SkillScoreRepository:
    """CRUD for skill score tracking."""

    @staticmethod
    def record(db: DBSession, skill_name: str, category: str, score: float, session_id: int = None) -> SkillScore:
        entry = SkillScore(
            skill_name=skill_name,
            category=category,
            score=score,
            session_id=session_id,
        )
        db.add(entry)
        db.commit()
        db.refresh(entry)
        return entry

    @staticmethod
    def get_latest(db: DBSession, skill_name: str) -> Optional[SkillScore]:
        return (
            db.query(SkillScore)
            .filter(SkillScore.skill_name == skill_name)
            .order_by(SkillScore.recorded_at.desc(), SkillScore.id.desc())
            .first()
        )

    @staticmethod
    def get_history(db: DBSession, skill_name: str, limit: int = 10) -> list[SkillScore]:
        return (
            db.query(SkillScore)
            .filter(SkillScore.skill_name == skill_name)
            .order_by(SkillScore.recorded_at.desc())
            .limit(limit)
            .all()
        )

    @staticmethod
    def get_all_latest(db: DBSession) -> list[SkillScore]:
        """Get the most recent score for each skill."""
        from sqlalchemy import func

        subquery = (
            db.query(
                SkillScore.skill_name,
                func.max(SkillScore.recorded_at).label("latest"),
            )
            .group_by(SkillScore.skill_name)
            .subquery()
        )
        return (
            db.query(SkillScore)
            .join(
                subquery,
                (SkillScore.skill_name == subquery.c.skill_name)
                & (SkillScore.recorded_at == subquery.c.latest),
            )
            .all()
        )

    @staticmethod
    def get_history_by_category(
        db: DBSession, category: str, session_type: Optional[str] = None, limit_per_skill: int = 12
    ) -> dict[str, list[dict]]:
        """Return per-skill score history for a category (optionally scoped to a
        session_type via the SkillScore.session_id → Session join), oldest→newest.

        Used for the social progress dashboard. Avoids the cross-mode skill_name
        collision (e.g. "confidence" exists in both social and interview) by
        filtering on category and, when given, the owning session's type.
        """
        q = db.query(SkillScore).filter(SkillScore.category == category)
        if session_type:
            q = q.join(Session, SkillScore.session_id == Session.id).filter(
                Session.session_type == session_type
            )
        rows = q.order_by(SkillScore.recorded_at.asc(), SkillScore.id.asc()).all()

        history: dict[str, list[dict]] = {}
        for r in rows:
            history.setdefault(r.skill_name, []).append(
                {"score": r.score, "at": r.recorded_at.isoformat() if r.recorded_at else None}
            )
        # Keep only the most recent N points per skill.
        for k in history:
            history[k] = history[k][-limit_per_skill:]
        return history


# ──────────────────────────────────────────────
# Mistakes
# ──────────────────────────────────────────────


class MistakeRepository:
    """CRUD for mistake tracking."""

    @staticmethod
    def add_or_increment(
        db: DBSession,
        original_text: str,
        correction: str,
        explanation: str = "",
        category: str = "grammar",
    ) -> Mistake:
        """Add a new mistake or increment frequency if similar one exists."""
        existing = (
            db.query(Mistake)
            .filter(
                Mistake.original_text == original_text,
                Mistake.resolved == False,
            )
            .first()
        )
        if existing:
            existing.frequency += 1
            existing.last_seen = datetime.utcnow()
            db.commit()
            db.refresh(existing)
            return existing

        mistake = Mistake(
            original_text=original_text,
            correction=correction,
            explanation=explanation,
            category=category,
        )
        db.add(mistake)
        db.commit()
        db.refresh(mistake)
        return mistake

    @staticmethod
    def get_recurring(db: DBSession, min_frequency: int = 2, limit: int = 10) -> list[Mistake]:
        """Get mistakes that keep recurring."""
        return (
            db.query(Mistake)
            .filter(Mistake.resolved == False, Mistake.frequency >= min_frequency)
            .order_by(Mistake.frequency.desc())
            .limit(limit)
            .all()
        )

    @staticmethod
    def get_unresolved(db: DBSession, limit: int = 20) -> list[Mistake]:
        return (
            db.query(Mistake)
            .filter(Mistake.resolved == False)
            .order_by(Mistake.frequency.desc())
            .limit(limit)
            .all()
        )

    @staticmethod
    def resolve(db: DBSession, mistake_id: int) -> Optional[Mistake]:
        mistake = db.query(Mistake).filter(Mistake.id == mistake_id).first()
        if mistake:
            mistake.resolved = True
            mistake.resolved_at = datetime.utcnow()
            db.commit()
            db.refresh(mistake)
        return mistake


# ──────────────────────────────────────────────
# Vocabulary
# ──────────────────────────────────────────────


class VocabularyRepository:
    """CRUD for vocabulary tracking."""

    @staticmethod
    def add(
        db: DBSession,
        word: str,
        context: str = "",
        definition: str = "",
        example_usage: str = "",
    ) -> Vocabulary:
        from sqlalchemy import func

        normalized = (word or "").strip()
        existing = db.query(Vocabulary).filter(func.lower(Vocabulary.word) == normalized.lower()).first()
        if existing:
            existing.last_seen = datetime.utcnow()
            if context:
                existing.context = context
            if definition:
                existing.definition = definition
            if example_usage:
                existing.example_usage = example_usage
            db.commit()
            db.refresh(existing)
            return existing

        vocab = Vocabulary(
            word=normalized,
            context=context,
            definition=definition,
            example_usage=example_usage,
        )
        db.add(vocab)
        try:
            db.commit()
            db.refresh(vocab)
            return vocab
        except IntegrityError:
            db.rollback()
            existing = db.query(Vocabulary).filter(
                func.lower(Vocabulary.word) == normalized.lower()
            ).first()
            if existing is None:
                raise
            existing.last_seen = datetime.utcnow()
            if context:
                existing.context = context
            if definition:
                existing.definition = definition
            if example_usage:
                existing.example_usage = example_usage
            db.commit()
            db.refresh(existing)
            return existing

    @staticmethod
    def get_learning(db: DBSession, limit: int = 20) -> list[Vocabulary]:
        """Get words still being learned (not mastered)."""
        return (
            db.query(Vocabulary)
            .filter(Vocabulary.mastery_level < 4)
            .order_by(Vocabulary.last_seen.desc())
            .limit(limit)
            .all()
        )

    @staticmethod
    def update_mastery(db: DBSession, vocab_id: int, mastery_level: int) -> Optional[Vocabulary]:
        vocab = db.query(Vocabulary).filter(Vocabulary.id == vocab_id).first()
        if vocab:
            vocab.mastery_level = mastery_level
            vocab.last_seen = datetime.utcnow()
            db.commit()
            db.refresh(vocab)
        return vocab


# ──────────────────────────────────────────────
# Coaching Memory
# ──────────────────────────────────────────────


class CoachingMemoryRepository:
    """CRUD for long-term coaching observations."""

    @staticmethod
    def set(db: DBSession, key: str, value: str, category: str = "observation", confidence: float = 0.5) -> CoachingMemory:
        """Set or update a memory entry."""
        existing = db.query(CoachingMemory).filter(CoachingMemory.key == key).first()
        if existing:
            existing.value = value
            existing.category = category
            existing.confidence = confidence
            existing.updated_at = datetime.utcnow()
            db.commit()
            db.refresh(existing)
            return existing

        memory = CoachingMemory(key=key, value=value, category=category, confidence=confidence)
        db.add(memory)
        db.commit()
        db.refresh(memory)
        return memory

    @staticmethod
    def get(db: DBSession, key: str) -> Optional[CoachingMemory]:
        return db.query(CoachingMemory).filter(CoachingMemory.key == key).first()

    @staticmethod
    def get_all(db: DBSession) -> list[CoachingMemory]:
        return db.query(CoachingMemory).order_by(CoachingMemory.updated_at.desc()).all()

    @staticmethod
    def get_by_category(db: DBSession, category: str) -> list[CoachingMemory]:
        return (
            db.query(CoachingMemory)
            .filter(CoachingMemory.category == category)
            .order_by(CoachingMemory.updated_at.desc())
            .all()
        )


# ──────────────────────────────────────────────
# Document Artifacts
# ──────────────────────────────────────────────


class DocumentArtifactRepository:
    """CRUD for uploaded documents (presentations, resumes)."""

    @staticmethod
    def create(
        db: DBSession,
        doc_type: str,
        filename: str,
        parsed_content: dict,
        session_id: Optional[int] = None,
    ) -> DocumentArtifact:
        artifact = DocumentArtifact(
            doc_type=doc_type,
            filename=filename,
            parsed_content=parsed_content,
            session_id=session_id,
        )
        db.add(artifact)
        db.commit()
        db.refresh(artifact)
        return artifact

    @staticmethod
    def get(db: DBSession, artifact_id: int) -> Optional[DocumentArtifact]:
        return db.query(DocumentArtifact).filter(DocumentArtifact.id == artifact_id).first()

    @staticmethod
    def get_by_session(db: DBSession, session_id: int) -> Optional[DocumentArtifact]:
        return (
            db.query(DocumentArtifact)
            .filter(DocumentArtifact.session_id == session_id)
            .order_by(DocumentArtifact.created_at.desc())
            .first()
        )

    @staticmethod
    def attach_session(db: DBSession, artifact_id: int, session_id: int) -> Optional[DocumentArtifact]:
        artifact = db.query(DocumentArtifact).filter(DocumentArtifact.id == artifact_id).first()
        if artifact:
            artifact.session_id = session_id
            db.commit()
            db.refresh(artifact)
        return artifact


# ──────────────────────────────────────────────
# Durable adaptive interview state
# ──────────────────────────────────────────────


class AdaptiveInterviewStateRepository:
    """One versioned orchestration snapshot per canonical interview session."""

    @staticmethod
    def create_with_session(
        db: DBSession,
        *,
        topic: str,
        difficulty_level: int,
        resume_artifact_id: Optional[int] = None,
        **state_fields,
    ) -> tuple[Session, AdaptiveInterviewState]:
        """Atomically create the canonical session, optional link, and state."""
        session = Session(
            session_type="interview",
            topic=topic,
            difficulty_level=difficulty_level,
            transcript=list(state_fields.get("transcript") or []),
        )
        try:
            db.add(session)
            db.flush()
            if resume_artifact_id:
                artifact = db.query(DocumentArtifact).filter(
                    DocumentArtifact.id == resume_artifact_id,
                    DocumentArtifact.doc_type == "resume",
                ).first()
                if not artifact:
                    raise ValueError("resume_artifact_id must reference an uploaded resume.")
                # The adaptive state stores the reusable artifact reference in
                # config. Do not steal the artifact's legacy owning session.
            state = AdaptiveInterviewState(session_id=session.id, **state_fields)
            db.add(state)
            db.commit()
            db.refresh(session)
            db.refresh(state)
            return session, state
        except Exception:
            db.rollback()
            raise

    @staticmethod
    def create(db: DBSession, session_id: int, **fields) -> AdaptiveInterviewState:
        state = AdaptiveInterviewState(session_id=session_id, **fields)
        db.add(state)
        db.commit()
        db.refresh(state)
        return state

    @staticmethod
    def get(db: DBSession, session_id: int) -> Optional[AdaptiveInterviewState]:
        return (
            db.query(AdaptiveInterviewState)
            .filter(AdaptiveInterviewState.session_id == session_id)
            .first()
        )

    @staticmethod
    def update(db: DBSession, session_id: int, **fields) -> Optional[AdaptiveInterviewState]:
        state = AdaptiveInterviewStateRepository.get(db, session_id)
        if not state:
            return None
        for key, value in fields.items():
            if hasattr(state, key):
                setattr(state, key, value)
        state.updated_at = datetime.utcnow()
        db.commit()
        db.refresh(state)
        return state


# ──────────────────────────────────────────────
# Strict Reports
# ──────────────────────────────────────────────


class StrictReportRepository:
    """CRUD for strict 0-100 scoring reports."""

    @staticmethod
    def create(
        db: DBSession,
        session_id: int,
        mode: str,
        overall_score: float,
        category_scores: dict,
        top_actions: list,
        strengths: list,
        confidence_note: str,
        summary: str = "",
    ) -> StrictReport:
        report = StrictReport(
            session_id=session_id,
            mode=mode,
            overall_score=overall_score,
            category_scores=category_scores,
            top_actions=top_actions,
            strengths=strengths,
            confidence_note=confidence_note,
            summary=summary,
        )
        db.add(report)
        db.commit()
        db.refresh(report)
        return report

    @staticmethod
    def get_by_session(db: DBSession, session_id: int) -> Optional[StrictReport]:
        return (
            db.query(StrictReport)
            .filter(StrictReport.session_id == session_id)
            .order_by(StrictReport.created_at.desc())
            .first()
        )

    @staticmethod
    def get_recent_completed(db: DBSession, limit: int = 20) -> list[StrictReport]:
        """Return only reports whose owning practice session completed."""
        return (
            db.query(StrictReport)
            .join(Session, StrictReport.session_id == Session.id)
            .filter(
                Session.status == "completed",
                Session.progress_eligible.is_(True),
                StrictReport.mode == Session.session_type,
            )
            .order_by(StrictReport.created_at.desc(), StrictReport.id.desc())
            .limit(limit)
            .all()
        )

    @staticmethod
    def get_recent_completed_by_mode(
        db: DBSession, mode: str, limit: int = 30
    ) -> list[StrictReport]:
        """Return completed strict reports for one matching practice mode only."""
        return (
            db.query(StrictReport)
            .join(Session, StrictReport.session_id == Session.id)
            .filter(
                Session.status == "completed",
                Session.progress_eligible.is_(True),
                Session.session_type == mode,
                StrictReport.mode == mode,
            )
            .order_by(StrictReport.created_at.desc(), StrictReport.id.desc())
            .limit(limit)
            .all()
        )