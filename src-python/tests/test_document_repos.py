"""
Tests for DocumentArtifact and StrictReport models/repositories.
"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Session as SessionModel  # noqa: F401 ensure models registered
from app.repositories import (
    SessionRepository,
    DocumentArtifactRepository,
    StrictReportRepository,
)


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(bind=engine)
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()


def test_document_artifact_roundtrip(db):
    parsed = {
        "filename": "deck.pptx",
        "slide_count": 2,
        "slides": [
            {"index": 1, "title": "Intro", "bullets": ["a", "b"], "notes": "", "text": "Intro a b"},
            {"index": 2, "title": "End", "bullets": [], "notes": "", "text": "End"},
        ],
    }
    art = DocumentArtifactRepository.create(
        db, doc_type="presentation", filename="deck.pptx", parsed_content=parsed
    )
    assert art.id is not None

    fetched = DocumentArtifactRepository.get(db, art.id)
    assert fetched.doc_type == "presentation"
    assert fetched.parsed_content["slide_count"] == 2
    assert fetched.parsed_content["slides"][0]["title"] == "Intro"


def test_attach_session_and_get_by_session(db):
    session = SessionRepository.create(db, session_type="presentation", topic="Deck")
    art = DocumentArtifactRepository.create(
        db, doc_type="presentation", filename="d.pptx", parsed_content={"slides": []}
    )
    DocumentArtifactRepository.attach_session(db, art.id, session.id)

    fetched = DocumentArtifactRepository.get_by_session(db, session.id)
    assert fetched is not None
    assert fetched.id == art.id


def test_strict_report_roundtrip(db):
    session = SessionRepository.create(db, session_type="presentation", topic="Deck")
    report = StrictReportRepository.create(
        db,
        session_id=session.id,
        mode="presentation",
        overall_score=72.5,
        category_scores={"structure": 80, "clarity": 65, "delivery": 70},
        top_actions=["Reduce filler words", "Slow down", "Add a clear closing"],
        strengths=["Good structure"],
        confidence_note="Practice pacing to sound more assured.",
        summary="Solid but wordy.",
    )
    assert report.id is not None

    fetched = StrictReportRepository.get_by_session(db, session.id)
    assert fetched.overall_score == 72.5
    assert fetched.category_scores["structure"] == 80
    assert len(fetched.top_actions) == 3
