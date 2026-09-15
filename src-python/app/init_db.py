"""Database initialization and small idempotent SQLite schema upgrades."""

from sqlalchemy import inspect, text

from app.database import engine, SessionLocal, Base
from app.models import (  # noqa: F401 — imported so Base.metadata knows about them
    UserProfile,
    Session,
    SessionSummary,
    SkillScore,
    Mistake,
    Vocabulary,
    CoachingMemory,
    DocumentArtifact,
    ProductEvent,
    AdaptiveInterviewState,
    AdaptiveInterviewTurn,
    AadharSessionState,
    AadharSection,
    TarkSessionState,
    TarkTurn,
    HonslaSessionState,
    HonslaRecordingSection,
    HonslaScriptOperation,
    StrictReport,
)
from app.repositories import ProfileRepository


_SESSION_COLUMNS = {
    # Historical and synthetic rows intentionally remain ineligible.
    "progress_eligible": "BOOLEAN NOT NULL DEFAULT 0",
}


_STRICT_REPORT_COLUMNS = {
    "metrics": "JSON",
    "pronunciation_assessment": "JSON",
    "vocabulary_recommendations": "JSON",
    "report_payload": "JSON",
}


_ADAPTIVE_STATE_COLUMNS = {
    "access_token_hash": "VARCHAR(64)",
    "state_version": "INTEGER NOT NULL DEFAULT 0",
    "operation_kind": "VARCHAR(20)",
    "operation_token": "VARCHAR(64)",
    "operation_expires_at": "DATETIME",
    "finalization_status": "VARCHAR(20) NOT NULL DEFAULT 'idle'",
    "finalization_payload": "JSON",
}


_HONSLA_STATE_COLUMNS = {
    "rehearsal_phase": "VARCHAR(30) NOT NULL DEFAULT 'practice_workspace'",
}


def _upgrade_sqlite_schema() -> None:
    """Upgrade databases created before durable ownership/claim support.

    ``create_all`` cannot add columns or constraints to an existing SQLite
    table. These statements are intentionally additive and safe to re-run.
    Legacy adaptive sessions have no recoverable capability token and therefore
    remain inaccessible; users must start a new interview.
    """
    if engine.dialect.name != "sqlite":
        return

    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    if "sessions" in tables:
        existing = {column["name"] for column in inspector.get_columns("sessions")}
        with engine.begin() as connection:
            for name, definition in _SESSION_COLUMNS.items():
                if name not in existing:
                    connection.execute(text(
                        f"ALTER TABLE sessions ADD COLUMN {name} {definition}"
                    ))

    if "adaptive_interview_states" in tables:
        existing = {column["name"] for column in inspector.get_columns("adaptive_interview_states")}
        with engine.begin() as connection:
            for name, definition in _ADAPTIVE_STATE_COLUMNS.items():
                if name not in existing:
                    connection.execute(text(
                        f"ALTER TABLE adaptive_interview_states ADD COLUMN {name} {definition}"
                    ))

    if "honsla_session_states" in tables:
        existing = {column["name"] for column in inspector.get_columns("honsla_session_states")}
        with engine.begin() as connection:
            for name, definition in _HONSLA_STATE_COLUMNS.items():
                if name not in existing:
                    connection.execute(text(
                        f"ALTER TABLE honsla_session_states ADD COLUMN {name} {definition}"
                    ))

    if "strict_reports" in tables:
        existing_report_columns = {
            column["name"] for column in inspector.get_columns("strict_reports")
        }
        with engine.begin() as connection:
            for name, definition in _STRICT_REPORT_COLUMNS.items():
                if name not in existing_report_columns:
                    connection.execute(text(
                        f"ALTER TABLE strict_reports ADD COLUMN {name} {definition}"
                    ))
            # Keep the most recently inserted canonical row before enforcing
            # one report per session on databases created by older releases.
            connection.execute(text(
                "DELETE FROM strict_reports WHERE id NOT IN "
                "(SELECT MAX(id) FROM strict_reports GROUP BY session_id)"
            ))
            connection.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_strict_reports_session_id "
                "ON strict_reports(session_id)"
            ))

    if "vocabulary" in tables:
        with engine.begin() as connection:
            connection.execute(text(
                "DELETE FROM vocabulary WHERE id NOT IN "
                "(SELECT MIN(id) FROM vocabulary GROUP BY lower(word))"
            ))
            connection.execute(text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_vocabulary_word_nocase "
                "ON vocabulary(lower(word))"
            ))


def init_database():
    """Create/upgrade all tables and ensure a default profile row exists."""
    Base.metadata.create_all(bind=engine)
    _upgrade_sqlite_schema()

    db = SessionLocal()
    try:
        ProfileRepository.ensure_exists(db)
    finally:
        db.close()

    print("[db] Database initialized successfully.")
