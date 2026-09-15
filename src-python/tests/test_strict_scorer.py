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
from app.engines.strict_scorer import (
    ADAPTIVE_INTERVIEW_CATEGORIES,
    PRESENTATION_CATEGORIES,
    StrictScorer,
)
from tests._evidence import LONG_SPEECH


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
            "grammar": 40, "pronunciation": 40, "filler_control": 30, "pace": 50, "slide_coverage": 55,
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
        delivery_text="Um, so, like, this is basically the intro... " + LONG_SPEECH,
        qa_text="Q: What was the impact? A: Um, it was good I think, we saw real growth.",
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


def test_interview_scoring_rejects_incomplete_categories(db):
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
    with pytest.raises(ValueError, match="incomplete"):
        scorer.score_interview(
            session_id=session.id,
            resume_summary="Software engineer, 4 years, Python",
            transcript_text="Q: Tell me about a project you are proud of. A: " + LONG_SPEECH,
        )

    assert StrictReportRepository.get_by_session(db, session.id) is None


def test_adaptive_interview_preserves_genuinely_unassessed_categories(db):
    category_scores = {key: 72 for key in ADAPTIVE_INTERVIEW_CATEGORIES}
    category_scores["reasoning_depth"] = None
    fake_response = {
        "category_scores": category_scores,
        "overall_score": 72,
        "top_actions": ["Quantify impact", "Explain trade-offs", "Use tighter structure"],
        "strengths": ["Clear examples"],
        "confidence_note": "Lead with the decision.",
        "summary": "Enough evidence was available for a partial, truthful assessment.",
    }

    result = StrictScorer(db, llm=FakeLLM(fake_response)).score_adaptive_interview(
        session_id=1,
        blueprint_summary="Behavioral interview",
        transcript_text="Candidate: " + "evidence " * 220,
        candidate_text="evidence " * 220,
        evidence_summary="communication: OBSERVED",
        metrics={"duration_seconds": 180},
        persist=False,
    )

    assert result.category_scores["reasoning_depth"] is None
    assert result.category_scores["communication"] == 72
