"""Tests for the ProjectDefenseEngine with a fake LLM."""

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Session as SessionModel  # noqa: F401
from app.repositories import StrictReportRepository
from app.engines.project_defense import ProjectDefenseEngine, list_panel_types


class FakeLLM:
    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        if "Generate" in prompt and "questions" in prompt:
            return json.dumps({"questions": [
                "Why did you choose this architecture over a simpler one?",
                "How does this scale to a million users?",
                "What's the biggest security risk here?",
            ]})
        if "next question/line" in prompt or "next line to say" in (system_prompt or "").lower():
            return "That's hand-wavy — be specific: what exactly happens under load?"
        # scoring
        return json.dumps({
            "category_scores": {
                "understanding_depth": 58, "defense_of_decisions": 52,
                "technical_credibility": 55, "clarity": 62, "handling_pressure": 48,
            },
            "overall_score": 55,
            "poke_holes": ["No load testing mentioned", "Auth design unclear"],
            "top_actions": ["Justify architecture choice", "Add metrics", "Prepare for scale questions"],
            "strengths": ["Clear problem statement"],
            "confidence_note": "Back decisions with concrete reasoning.",
            "summary": "Decent presentation, defense needs more rigor.",
        })


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    S = sessionmaker(bind=engine)
    s = S()
    try:
        yield s
    finally:
        s.close()


def test_panel_types_listed():
    panels = list_panel_types()
    keys = {p["key"] for p in panels}
    assert {"investor", "technical", "academic", "hackathon"} <= keys


def test_full_defense_flow(db):
    engine = ProjectDefenseEngine(db, llm=FakeLLM())
    start = engine.start(
        {"title": "PayFlow", "problem": "Slow payments", "solution": "New API",
         "tech": "Python, Postgres", "role": "Lead dev", "results": "40% faster"},
        panel_type="technical", intensity=4,
    )
    assert start["project_title"] == "PayFlow"
    assert start["opening_message"]

    from tests._evidence import LONG_SPEECH
    engine.add_presentation(LONG_SPEECH)

    q = engine.begin_grill()
    assert q["question"]
    assert q["total_questions"] == 11  # Bounded maximum, not a fixed requirement.
    assert q["defense_stage"] == "main"

    response = None
    for _ in range(11):
        response = engine.answer(
            "I personally designed the event-driven architecture and chose it over the "
            "simpler synchronous alternative after measuring latency and throughput. The "
            "trade-off is added operational complexity, our result was forty percent lower "
            "tail latency, and the biggest current limitation is incomplete load testing."
        )
        if response["grill_complete"]:
            break
    assert response is not None
    assert response["grill_complete"] is True

    report = engine.finish()
    assert report["overall_score"] == 55
    assert "understanding_depth" in report["category_scores"]
    assert report["poke_holes"]

    stored = StrictReportRepository.get_by_session(db, engine.session_id)
    assert stored is not None
    assert stored.mode == "project_defense"
