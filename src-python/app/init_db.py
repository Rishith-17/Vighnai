"""
Database initialization — creates all tables and ensures a profile exists.
"""

from app.database import engine, SessionLocal, Base
from app.models import (  # noqa: F401 — imported so Base.metadata knows about them
    UserProfile,
    Session,
    SessionSummary,
    SkillScore,
    Mistake,
    Vocabulary,
    CoachingMemory,
)
from app.repositories import ProfileRepository


def init_database():
    """Create all tables and ensure a default profile row exists."""
    Base.metadata.create_all(bind=engine)

    db = SessionLocal()
    try:
        ProfileRepository.ensure_exists(db)
    finally:
        db.close()

    print("[db] Database initialized successfully.")
