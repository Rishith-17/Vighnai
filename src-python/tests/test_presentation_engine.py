"""
Tests for the PresentationEngine — uses a fake LLM.
"""

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Session as SessionModel  # noqa: F401
from app.repositories import DocumentArtifactRepository, StrictReportRepository
from app.engines.presentation import PresentationEngine


class ScriptedLLM:
    """
    Returns JSON responses based on keywords in the prompt so different
    engine stages get sensible canned answers.
    """

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        if "generate" in prompt.lower() and "questions" in prompt.lower():
            return json.dumps({"questions": ["What was the impact?", "Why this approach?"]})
        if "presentation coach preparing" in prompt.lower():
            return json.dumps({
                "focus_points": ["Clear opening", "Cover results"],
                "opening_tip": "State your goal first.",
                "estimated_minutes": 2,
                "encouragement": "You've got this.",
            })
        # Scoring
        return json.dumps({
            "category_scores": {
                "structure": 60, "clarity": 55, "delivery_confidence": 50,
                "filler_control": 45, "pace": 58, "slide_coverage": 65,
                "engagement": 52, "qa_handling": 48,
            },
            "overall_score": 54,
            "top_actions": ["Reduce fillers", "Stronger closing", "Slow down"],
            "strengths": ["Covered slides"],
            "confidence_note": "Use definite statements.",
            "summary": "Reasonable but needs polish.",
        })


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


def _make_artifact(db):
    parsed = {
        "filename": "deck.pptx",
        "slide_count": 2,
        "slides": [
            {"index": 1, "title": "Intro", "bullets": ["Problem", "Goal"], "notes": "", "text": "Intro"},
            {"index": 2, "title": "Results", "bullets": ["40% growth"], "notes": "", "text": "Results"},
        ],
    }
    return DocumentArtifactRepository.create(
        db, doc_type="presentation", filename="deck.pptx", parsed_content=parsed
    )


def test_full_deck_flow(db):
    artifact = _make_artifact(db)
    engine = PresentationEngine(db, llm=ScriptedLLM())

    start = engine.start_from_document(artifact.id, mode="full")
    assert start["mode"] == "full"
    assert len(start["slides_in_scope"]) == 2
    assert "focus_points" in start["plan"]

    engine.add_delivery("Hello, today I'll talk about our results.")
    engine.add_delivery("We achieved 40% growth this year.")

    qa = engine.begin_qa()
    assert qa["question"] == "What was the impact?"
    assert qa["total_questions"] == 2

    nxt = engine.answer_qa("The impact was significant revenue growth.")
    assert nxt["qa_complete"] is False
    done = engine.answer_qa("We chose this approach for scalability.")
    assert done["qa_complete"] is True

    report = engine.finish()
    assert report["overall_score"] == 54
    assert "qa_handling" in report["category_scores"]
    assert len(report["top_actions"]) == 3

    # Persisted
    stored = StrictReportRepository.get_by_session(db, engine.session_id)
    assert stored is not None
    assert stored.mode == "presentation"


def test_single_slide_flow(db):
    artifact = _make_artifact(db)
    engine = PresentationEngine(db, llm=ScriptedLLM())

    start = engine.start_from_document(artifact.id, mode="slide", slide_index=2)
    assert start["mode"] == "slide"
    assert len(start["slides_in_scope"]) == 1
    assert start["slides_in_scope"][0]["index"] == 2


def test_invalid_slide_index_raises(db):
    artifact = _make_artifact(db)
    engine = PresentationEngine(db, llm=ScriptedLLM())
    with pytest.raises(ValueError):
        engine.start_from_document(artifact.id, mode="slide", slide_index=99)
