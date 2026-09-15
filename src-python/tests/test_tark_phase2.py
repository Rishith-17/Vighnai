"""Behavioral tests for Tark's code-owned Phase 2 adaptive defense."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.engines.project_defense import ProjectDefenseEngine
from app.models import StrictReport, TarkSessionState


PROJECT = {
    "title": "PayFlow",
    "problem": "Small businesses waited too long for payment settlement.",
    "solution": "An event-driven settlement API.",
    "tech": "Python, Postgres, and a queue.",
    "role": "I led the API and data-model work.",
    "results": "P95 settlement latency improved by 40%.",
    "notes": "Load testing remains incomplete.",
}

RICH_PRESENTATION = " ".join([
    "Our users had a serious payment settlement problem that caused friction for small businesses.",
    "I led and built the API and data model for the solution.",
    "I chose an event-driven architecture after comparing it with a simpler synchronous alternative.",
    "The trade-off was more operational cost and queue complexity, but the throughput benefit was worth it.",
    "We measured a forty percent latency improvement with benchmarks and production metrics.",
    "The biggest limitation is incomplete load testing, so I need to validate the risk before claiming more.",
] * 8)


class AdaptiveTarkLLM:
    def __init__(self):
        self.calls: list[str] = []

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        self.calls.append(prompt)
        return json.dumps({
            "category_scores": {
                "understanding_depth": 70,
                "defense_of_decisions": 68,
                "technical_credibility": 66,
                "clarity": 72,
                "handling_pressure": 65,
            },
            "overall_score": 68,
            "poke_holes": ["Broaden the load-test evidence"],
            "top_actions": ["Quantify limits", "State trade-offs", "Prepare failure cases"],
            "strengths": ["Grounded decision-making"],
            "confidence_note": "Continue naming uncertainty directly.",
            "summary": "The defense showed a credible chain of reasoning.",
        })


@pytest.fixture()
def db():
    sql_engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(sql_engine)
    session = sessionmaker(bind=sql_engine)()
    try:
        yield session
    finally:
        session.close()
        sql_engine.dispose()


def _engine(db):
    llm = AdaptiveTarkLLM()
    engine = ProjectDefenseEngine(db, llm=llm)
    engine.start(PROJECT, panel_type="technical", intensity=4)
    return engine, llm


def test_code_owned_coverage_drives_bounded_main_and_cross_examination(db):
    engine, _llm = _engine(db)
    engine.add_presentation(RICH_PRESENTATION)
    first = engine.begin_grill()
    assert first["defense_stage"] == "main"
    assert first["main_exchange_range"] == [4, 8]
    assert first["cross_examination_range"] == [2, 3]
    assert first["question"]

    # Coverage is already observed, but the required minimum main exchanges is
    # still enforced before the defense can move into cross-examination.
    for _ in range(4):
        state = engine.answer("Because the measured latency was the decision criterion, I would revise it if the data changed.")
    assert state["defense_stage"] == "cross_examination"
    assert state["main_exchanges"] == 4
    assert "Assume" in state["question"]

    state = engine.answer("I would test that assumption against production metrics and compare the simpler alternative.")
    assert state["defense_stage"] == "cross_examination"
    assert state["cross_examination_exchanges"] == 1
    state = engine.answer("The limitation remains incomplete load testing, so I would not guarantee the result yet.")
    assert state["grill_complete"] is True
    assert state["defense_stage"] == "complete"
    assert state["cross_examination_exchanges"] == 2

    snapshot = engine.snapshot()
    assert all(item["status"] == "OBSERVED" for item in snapshot["coverage"].values())
    assert snapshot["defense_maturity"]["honesty_about_unknowns"] == "OBSERVED"
    assert snapshot["defense_maturity"]["trade_off_reasoning"] == "OBSERVED"
    assert snapshot["orchestrator_state"]["completion_reason"] == "sufficient_coverage"


def test_missing_coverage_cannot_end_early_and_maximum_budget_is_truthful(db):
    engine, _llm = _engine(db)
    engine.add_presentation("context " * 230)
    engine.begin_grill()

    for _ in range(6):
        state = engine.answer("I helped with the project.")
    assert state["defense_stage"] == "cross_examination"
    assert state["main_exchanges"] == 6

    for _ in range(3):
        state = engine.answer("It works well.")
    assert state["grill_complete"] is True
    assert state["completion_reason"] if "completion_reason" in state else True
    assert engine.snapshot()["orchestrator_state"]["completion_reason"] == "cross_examination_budget_reached"
    assert any(item["status"] == "UNKNOWN" for item in engine.snapshot()["coverage"].values())


def test_rehydration_preserves_adaptive_state_and_report_includes_code_owned_evidence(db):
    engine, llm = _engine(db)
    engine.add_presentation(RICH_PRESENTATION)
    engine.begin_grill()
    for _ in range(4):
        engine.answer("Because metrics showed the queue reduced latency, I would revise the design after new evidence.")

    session_id = engine.session_id
    recovered = ProjectDefenseEngine.rehydrate(db, session_id, llm=llm)
    before = recovered.current_grill_response()
    assert before["defense_stage"] == "cross_examination"
    assert before["main_exchanges"] == 4
    recovered.answer("I would validate the risk with a load test rather than guarantee that the system scales.")
    recovered.answer("The known limitation is incomplete load testing, and the next step is a measured failure drill.")

    report = recovered.finish()
    replay = ProjectDefenseEngine.rehydrate(db, session_id, llm=llm).finish()
    assert report == replay
    assert report["payload_version"] == 2
    assert report["defense_summary"]["completion"] == "complete"
    assert report["defense_summary"]["coverage"]["trade_off"] == "OBSERVED"
    assert report["defense_summary"]["defense_maturity"]["unsupported_bluffing"] != "CONCERN"
    assert len(llm.calls) == 1
    assert "CODE-OWNED DEFENSE EVIDENCE" in llm.calls[0]

    state = db.query(TarkSessionState).filter_by(session_id=session_id).one()
    stored = db.query(StrictReport).filter_by(session_id=session_id).one()
    assert state.final_report == report
    assert stored.report_payload["defense_summary"] == report["defense_summary"]
