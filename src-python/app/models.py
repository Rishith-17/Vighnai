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


class StrictReport(Base):
    """
    A strict 0-100 scoring report for presentation or resume-interview sessions.

    Stores per-category scores, overall score, top improvement actions, and a
    confidence upskilling note.
    """

    __tablename__ = "strict_reports"

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey("sessions.id"), nullable=False)
    mode = Column(String(30), nullable=False)  # presentation, resume_interview
    overall_score = Column(Float, default=0.0)  # 0-100
    category_scores = Column(JSON, default=dict)  # {category: score(0-100)}
    top_actions = Column(JSON, default=list)  # top-3 improvement actions
    strengths = Column(JSON, default=list)
    confidence_note = Column(Text, default="")
    summary = Column(Text, default="")
    created_at = Column(DateTime, default=datetime.utcnow)
