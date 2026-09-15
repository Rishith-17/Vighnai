"""
SQLAlchemy models for the English Coach personal database.
Stores user profile, sessions, summaries, skill scores, mistakes, vocabulary, and coaching memory.
"""

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Column,
    Integer,
    String,
    Float,
    Text,
    DateTime,
    Boolean,
    ForeignKey,
    JSON,
    Index,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import relationship

from app.database import Base


class UserProfile(Base):
    """Single user profile — this is a personal app so there's only one row."""

    __tablename__ = "user_profile"

    id = Column(Integer, primary_key=True, default=1)
    name = Column(String(100), default="")
    education = Column(String(200), default="")
    career_goal = Column(String(200), default="")
    target_role = Column(String(200), default="")
    current_english_level = Column(String(50), default="intermediate")  # beginner/intermediate/advanced
    main_goals = Column(JSON, default=list)  # List of goal strings
    interview_goals = Column(JSON, default=list)
    public_speaking_goals = Column(JSON, default=list)
    strengths = Column(JSON, default=list)
    weaknesses = Column(JSON, default=list)
    common_grammar_mistakes = Column(JSON, default=list)
    frequent_filler_words = Column(JSON, default=list)
    vocabulary_weaknesses = Column(JSON, default=list)
    speaking_habits = Column(JSON, default=list)
    interview_weaknesses = Column(JSON, default=list)
    confidence_weaknesses = Column(JSON, default=list)
    preferred_practice_duration = Column(Integer, default=15)  # minutes
    interests = Column(JSON, default=list)
    onboarding_completed = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Session(Base):
    """A practice session (conversation, interview, or confidence)."""

    __tablename__ = "sessions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_type = Column(String(50), nullable=False)  # conversation, interview, confidence
    topic = Column(String(200), default="")
    start_time = Column(DateTime, default=datetime.utcnow)
    end_time = Column(DateTime, nullable=True)
    duration_seconds = Column(Integer, default=0)
    transcript = Column(JSON, default=list)  # List of {role, text, timestamp}
    status = Column(String(20), default="active")  # active, completed, abandoned
    progress_eligible = Column(Boolean, nullable=False, default=False)
    difficulty_level = Column(Integer, default=3)  # 1-5
    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    summary = relationship("SessionSummary", back_populates="session", uselist=False)


class SessionSummary(Base):
    """Post-session analysis and feedback."""

    __tablename__ = "session_summaries"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), unique=True, nullable=False)
    important_mistakes = Column(JSON, default=list)  # List of {original, correction, explanation}
    repeated_mistakes = Column(JSON, default=list)
    new_vocabulary = Column(JSON, default=list)
    speaking_patterns = Column(JSON, default=list)
    confidence_observations = Column(JSON, default=list)
    what_improved = Column(JSON, default=list)
    what_needs_work = Column(JSON, default=list)
    recommended_next_practice = Column(String(300), default="")
    overall_score = Column(Float, nullable=True)  # 0-10
    strongest_area = Column(String(100), default="")
    biggest_weakness = Column(String(100), default="")
    created_at = Column(DateTime, default=datetime.utcnow)

    # Relationships
    session = relationship("Session", back_populates="summary")


class SkillScore(Base):
    """Track skill scores over time for trend visualization."""

    __tablename__ = "skill_scores"

    id = Column(Integer, primary_key=True, autoincrement=True)
    skill_name = Column(String(50), nullable=False)  # e.g., grammar, fluency, confidence
    category = Column(String(50), nullable=False)  # english, communication, interview, public_speaking
    score = Column(Float, nullable=False)  # 0-10
    session_id = Column(Integer, ForeignKey("sessions.id"), nullable=True)
    recorded_at = Column(DateTime, default=datetime.utcnow)


class Mistake(Base):
    """Track recurring mistakes for targeted coaching."""

    __tablename__ = "mistakes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    original_text = Column(Text, nullable=False)
    correction = Column(Text, nullable=False)
    explanation = Column(Text, default="")
    category = Column(String(50), default="grammar")  # grammar, vocabulary, pronunciation, structure
    frequency = Column(Integer, default=1)
    first_seen = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow)
    resolved = Column(Boolean, default=False)
    resolved_at = Column(DateTime, nullable=True)


class Vocabulary(Base):
    """Track vocabulary words/phrases the user struggles with or is learning."""

    __tablename__ = "vocabulary"

    id = Column(Integer, primary_key=True, autoincrement=True)
    word = Column(String(100), nullable=False)
    context = Column(Text, default="")  # Sentence/context where it appeared
    definition = Column(Text, default="")
    example_usage = Column(Text, default="")
    mastery_level = Column(Integer, default=1)  # 1=new, 2=seen, 3=used, 4=mastered
    first_seen = Column(DateTime, default=datetime.utcnow)
    last_seen = Column(DateTime, default=datetime.utcnow)


class CoachingMemory(Base):
    """Long-term coaching observations and facts about the user."""

    __tablename__ = "coaching_memory"

    id = Column(Integer, primary_key=True, autoincrement=True)
    key = Column(String(100), unique=True, nullable=False)  # e.g., "prefers_formal_english"
    value = Column(Text, nullable=False)
    category = Column(String(50), default="observation")  # observation, preference, fact
    confidence = Column(Float, default=0.5)  # How sure are we about this? 0-1
    updated_at = Column(DateTime, default=datetime.utcnow)


class DocumentArtifact(Base):
    """
    An uploaded document (presentation or resume) with parsed content.

    Stored so the parsed slides/resume text survive across multiple turns
    of a session without re-uploading.
    """

    __tablename__ = "document_artifacts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), nullable=True)
    doc_type = Column(String(30), nullable=False)  # presentation, resume
    filename = Column(String(300), default="")
    parsed_content = Column(JSON, default=dict)  # ParsedPresentation/ParsedResume dict
    created_at = Column(DateTime, default=datetime.utcnow)


class ProductEvent(Base):
    """Privacy-safe product funnel event with no user text or raw identifiers."""

    __tablename__ = "product_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    schema_version = Column(Integer, nullable=False, default=1)
    event_name = Column(String(50), nullable=False, index=True)
    mode = Column(String(30), nullable=True, index=True)
    source = Column(String(30), nullable=True)
    outcome = Column(String(20), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)


class AdaptiveInterviewState(Base):
    """Durable, versioned orchestration state for a Mulaqat interview."""

    __tablename__ = "adaptive_interview_states"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), unique=True, nullable=False, index=True)
    schema_version = Column(Integer, nullable=False, default=1)
    access_token_hash = Column(String(64), nullable=True)
    state_version = Column(Integer, nullable=False, default=0)
    operation_kind = Column(String(20), nullable=True)
    operation_token = Column(String(64), nullable=True)
    operation_expires_at = Column(DateTime, nullable=True)
    finalization_status = Column(String(20), nullable=False, default="idle")
    finalization_payload = Column(JSON, nullable=True)
    config = Column(JSON, default=dict)
    blueprint = Column(JSON, default=dict)
    orchestrator_state = Column(JSON, default=dict)
    evidence = Column(JSON, default=dict)
    usage = Column(JSON, default=dict)
    turn_responses = Column(JSON, default=dict)
    metrics = Column(JSON, default=dict)
    transcript = Column(JSON, default=list)
    final_report = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class AdaptiveInterviewTurn(Base):
    """Durable idempotency and lease record for one accepted candidate turn."""

    __tablename__ = "adaptive_interview_turns"
    __table_args__ = (
        UniqueConstraint("session_id", "client_turn_id", name="uq_adaptive_turn_session_client"),
        Index(
            "uq_adaptive_turn_processing_session",
            "session_id",
            unique=True,
            sqlite_where=text("status = 'processing'"),
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), nullable=False, index=True)
    client_turn_id = Column(String(128), nullable=False)
    request_hash = Column(String(64), nullable=False)
    status = Column(String(20), nullable=False, default="pending")
    claim_token = Column(String(64), nullable=True)
    base_state_version = Column(Integer, nullable=True)
    lease_expires_at = Column(DateTime, nullable=True)
    response = Column(JSON, nullable=True)
    attempt_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class AadharSessionState(Base):
    """Durable lifecycle and finalization state for fundamentals practice."""

    __tablename__ = "aadhar_session_states"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), unique=True, nullable=False, index=True)
    operation_kind = Column(String(20), nullable=True)
    operation_token = Column(String(64), nullable=True)
    operation_expires_at = Column(DateTime, nullable=True)
    finalization_status = Column(String(20), nullable=False, default="idle")
    finalization_payload = Column(JSON, nullable=True)
    final_report = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class AadharSection(Base):
    """Audio-free durable idempotency record for one fundamentals section."""

    __tablename__ = "aadhar_sections"
    __table_args__ = (
        UniqueConstraint("session_id", "client_section_id", name="uq_aadhar_section_session_client"),
        Index(
            "uq_aadhar_section_processing_session",
            "session_id",
            unique=True,
            sqlite_where=text("status = 'processing'"),
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), nullable=False, index=True)
    client_section_id = Column(String(128), nullable=False)
    request_sha256 = Column(String(64), nullable=False)
    status = Column(String(20), nullable=False, default="pending")
    claim_token = Column(String(64), nullable=True)
    lease_expires_at = Column(DateTime, nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    transcript = Column(Text, nullable=True)
    local_metrics = Column(JSON, nullable=True)
    pronunciation = Column(JSON, nullable=True)
    replay_response = Column(JSON, nullable=True)
    safe_error = Column(String(200), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class StrictReport(Base):
    """
    A strict 0-100 scoring report for presentation or resume-interview sessions.

    Stores per-category scores, overall score, top improvement actions, and a
    confidence upskilling note.
    """

    __tablename__ = "strict_reports"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), unique=True, nullable=False)
    mode = Column(String(30), nullable=False)  # presentation, resume_interview
    overall_score = Column(Float, default=0.0)  # 0-100
    category_scores = Column(JSON, default=dict)  # {category: score(0-100)}
    top_actions = Column(JSON, default=list)  # top-3 improvement actions
    strengths = Column(JSON, default=list)
    confidence_note = Column(Text, default="")
    summary = Column(Text, default="")
    metrics = Column(JSON, default=dict)
    pronunciation_assessment = Column(JSON, nullable=True)
    vocabulary_recommendations = Column(JSON, default=list)
    report_payload = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class TarkSessionState(Base):
    """Durable, versioned orchestration state for a Tark project-defense session."""

    __tablename__ = "tark_session_states"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), unique=True, nullable=False, index=True)
    schema_version = Column(Integer, nullable=False, default=1)
    access_token_hash = Column(String(64), nullable=False)
    state_version = Column(Integer, nullable=False, default=0)
    operation_kind = Column(String(20), nullable=True)
    operation_token = Column(String(64), nullable=True)
    operation_expires_at = Column(DateTime, nullable=True)
    finalization_status = Column(String(20), nullable=False, default="idle")
    finalization_payload = Column(JSON, nullable=True)
    config = Column(JSON, default=dict)
    orchestrator_state = Column(JSON, default=dict)
    coverage = Column(JSON, default=dict)
    defense_maturity = Column(JSON, default=dict)
    claims = Column(JSON, default=list)
    usage = Column(JSON, default=dict)
    metrics = Column(JSON, default=dict)
    transcript = Column(JSON, default=list)
    final_report = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class HonslaSessionState(Base):
    """Durable state for one Honsla stage-performance rehearsal."""

    __tablename__ = "honsla_session_states"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), unique=True, nullable=False, index=True)
    stage_format = Column(String(30), nullable=False)
    selected_language = Column(String(40), nullable=False)
    practice_path = Column(String(30), nullable=False)
    rehearsal_phase = Column(String(30), nullable=False, default="practice_workspace")
    own_script = Column(Text, nullable=True)
    event_brief = Column(JSON, nullable=True)
    generated_script = Column(Text, nullable=True)
    operation_kind = Column(String(30), nullable=True)
    operation_token = Column(String(64), nullable=True)
    operation_expires_at = Column(DateTime, nullable=True)
    finalization_status = Column(String(20), nullable=False, default="idle")
    finalization_payload = Column(JSON, nullable=True)
    final_report = Column(JSON, nullable=True)
    retention_expires_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class HonslaRecordingSection(Base):
    """Audio-free durable idempotency record for one Honsla recording section."""

    __tablename__ = "honsla_recording_sections"
    __table_args__ = (
        UniqueConstraint("session_id", "client_section_id", name="uq_honsla_section_session_client"),
        Index(
            "uq_honsla_section_processing_session",
            "session_id",
            unique=True,
            sqlite_where=text("status = 'processing'"),
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), nullable=False, index=True)
    client_section_id = Column(String(128), nullable=False)
    request_sha256 = Column(String(64), nullable=False)
    status = Column(String(20), nullable=False, default="pending")
    claim_token = Column(String(64), nullable=True)
    lease_expires_at = Column(DateTime, nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    canonical_transcript = Column(Text, nullable=True)
    local_metrics = Column(JSON, nullable=True)
    pronunciation_evidence = Column(JSON, nullable=True)
    provider_status = Column(JSON, nullable=True)
    replay_response = Column(JSON, nullable=True)
    safe_error = Column(String(200), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class HonslaScriptOperation(Base):
    """Durable, replay-safe generated-script request state without raw prompts."""

    __tablename__ = "honsla_script_operations"
    __table_args__ = (
        UniqueConstraint("session_id", "client_operation_id", name="uq_honsla_script_operation_session_client"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), nullable=False, index=True)
    client_operation_id = Column(String(128), nullable=False)
    brief_sha256 = Column(String(64), nullable=False)
    status = Column(String(20), nullable=False, default="pending")
    claim_token = Column(String(64), nullable=True)
    lease_expires_at = Column(DateTime, nullable=True)
    provider_status = Column(JSON, nullable=True)
    replay_response = Column(JSON, nullable=True)
    safe_error = Column(String(200), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class TarkTurn(Base):
    """Durable idempotency and lease record for one Tark speech submission."""

    __tablename__ = "tark_turns"
    __table_args__ = (
        UniqueConstraint("session_id", "client_turn_id", name="uq_tark_turn_session_client"),
        Index(
            "uq_tark_turn_processing_session",
            "session_id",
            unique=True,
            sqlite_where=text("status = 'processing'"),
        ),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), nullable=False, index=True)
    client_turn_id = Column(String(128), nullable=False)
    request_hash = Column(String(64), nullable=False)
    turn_kind = Column(String(20), nullable=False)
    status = Column(String(20), nullable=False, default="pending")
    claim_token = Column(String(64), nullable=True)
    base_state_version = Column(Integer, nullable=True)
    lease_expires_at = Column(DateTime, nullable=True)
    response = Column(JSON, nullable=True)
    attempt_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class DialogueSessionState(Base):
    """Durable state for one conversation, confidence, or social dialogue.

    Development-only: production dialogue state lives in the owner-scoped
    DynamoDB session record. This table keeps the local SQLite adapter equally
    restart-safe so behavior does not diverge between backends.
    """

    __tablename__ = "dialogue_session_states"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), unique=True, nullable=False, index=True)
    mode = Column(String(30), nullable=False)
    schema_version = Column(Integer, nullable=False, default=1)
    state = Column(JSON, default=dict)
    transcript = Column(JSON, default=list)
    finalization_payload = Column(JSON, nullable=True)
    final_report = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
