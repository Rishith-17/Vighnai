"""
Tests for the StrictScorer — uses a fake LLM to avoid real API calls.
"""

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Session as SessionModel  # noqa: F401 ensure registration
from app.repositories import (
    SessionRepository,
    StrictReportRepository,
    SkillScoreRepository,
    ProfileRepository,
)
from app.engines.strict_scorer import StrictScorer, PRESENTATION_CATEGORIES


class FakeLLM:
    """Returns a canned JSON response for single_prompt."""

    def __init__(self, response: dict):
        self._response = response

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        return json.dumps(self._response)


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


def test_presentation_scoring_persists(db):
    session = SessionRepository.create(db, session_type="presentation", topic="Deck")

    fake_response = {
        "category_scores": {
            "structure": 45, "clarity": 40, "delivery_confidence": 35,
            "filler_control": 30, "pace": 50, "slide_coverage": 55,
            "engagement": 42, "qa_handling": 38,
        },
        "overall_score": 42,
        "top_actions": [
            "Cut filler words like 'um' and 'like'",
            "Add a clear opening and closing",
            "Slow down and pause between points",
        ],
        "strengths": ["Covered the main slide content"],
        "confidence_note": "Speak in shorter, definite statements to sound assured.",
        "summary": "A hesitant, filler-heavy delivery that needs structure.",
    }

    scorer = StrictScorer(db, llm=FakeLLM(fake_response))
    result = scorer.score_presentation(
        session_id=session.id,
        slides_summary="Slide 1: Intro; Slide 2: Results",
        delivery_text="Um, so, like, this is basically the intro...",
        qa_text="Q: What was the impact? A: Um, it was good I think.",
    )

    # Strict low score preserved
    assert result.overall_score == 42
    assert len(result.top_actions) == 3
    assert "filler" in result.top_actions[0].lower()

    # Report persisted
    report = StrictReportRepository.get_by_session(db, session.id)
    assert report is not None
    assert report.overall_score == 42
    assert set(report.category_scores.keys()) == set(PRESENTATION_CATEGORIES.keys())

    # SkillScores persisted (mapped to 0-10) including overall
    latest = SkillScoreRepository.get_all_latest(db)
    skill_names = {s.skill_name for s in latest}
    assert "structure" in skill_names
    assert "presentation_overall" in skill_names
    overall_skill = next(s for s in latest if s.skill_name == "presentation_overall")
    assert overall_skill.score == pytest.approx(4.2, abs=0.01)

    # Weaknesses fed into profile
    profile = ProfileRepository.get(db)
    assert any("[presentation]" in w for w in (profile.weaknesses or []))


def test_interview_scoring_missing_category_defaults(db):
    session = SessionRepository.create(db, session_type="resume_interview", topic="Interview")

    # Deliberately omit some categories to test normalization
    fake_response = {
        "category_scores": {"resume_relevance": 70, "communication": 65},
        "overall_score": 68,
        "top_actions": ["Use STAR format", "Give concrete metrics", "Be more concise"],
        "strengths": ["Clear communication"],
        "confidence_note": "Lead with results.",
        "summary": "Decent but needs structure.",
    }

    scorer = StrictScorer(db, llm=FakeLLM(fake_response))
    result = scorer.score_interview(
        session_id=session.id,
        resume_summary="Software engineer, 4 years, Python",
        transcript_text="Q: Tell me about a project. A: I built an API.",
    )

    # Missing categories default to 50
    assert result.category_scores["structure_star"] == 50.0
    assert result.category_scores["resume_relevance"] == 70.0
    assert result.overall_score == 68
