"""
SQLite database connection and session management.
"""

import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase

from app.config import settings


# This module is imported for its declarative Base even in production, where the
# filesystem is read-only and no local database is ever opened. Creating the
# directory is therefore best-effort and never fatal at import time.
try:
    os.makedirs(os.path.dirname(settings.db_path) or ".", exist_ok=True)
except OSError:
    pass

engine = create_engine(
    f"sqlite:///{settings.db_path}",
    # SQLAlchemy echo includes bound values (including transcripts), so keep it
    # disabled and use the allow-listed structured application logger instead.
    echo=False,
    connect_args={"check_same_thread": False, "timeout": 30},
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy models."""
    pass


def require_local_sqlite() -> None:
    """Refuse to open local SQLite outside local development.

    Production persistence is owner-scoped DynamoDB. This is a safety net so a
    future code path cannot silently reintroduce shared, unscoped local state.
    """
    if not settings.is_development:
        raise RuntimeError(
            "Local SQLite is unavailable outside development; "
            "production requires owner-scoped DynamoDB persistence."
        )


def get_db():
    """Dependency that provides a development-only database session."""
    require_local_sqlite()
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
