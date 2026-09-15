"""Compatibility and core behavior tests for the Mulaqat InterviewEngine."""

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.engines.interview import InterviewEngine, INTERVIEW_PHASES, PHASE_INSTRUCTIONS
from app.engines.strict_scorer import ADAPTIVE_INTERVIEW_CATEGORIES
from app.repositories import ProfileRepository
from tests._evidence import LONG_SPEECH


class ScriptedLLM:
    def __init__(self, status="OBSERVED", action="advance", signal="steady"):
        self.status = status
        self.action = action
        self.signal = signal
        self.calls = []

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        self.calls.append(prompt)
        if "MULAQAT_ADAPTIVE_DECISION_V1" in prompt:
            competency = prompt.split("CURRENT COMPETENCY: ", 1)[1].splitlines()[0]
            return json.dumps({
                "answer_summary": "The candidate gave a concrete example.",
                "evidence_updates": [{"competency": competency, "status": self.status, "note": "Specific example supplied."}],
                "recommended_action": self.action,
                "difficulty_signal": self.signal,
                "spoken_question": "What concrete example would you use for the next competency?",
            })
        return json.dumps({
            "category_scores": {key: 70 for key in ADAPTIVE_INTERVIEW_CATEGORIES},
            "overall_score": 70,
            "top_actions": ["Quantify impact", "State trade-offs", "Answer more concisely"],
            "strengths": ["Relevant examples"],
            "confidence_note": "Lead with your decision and result.",
            "summary": "A solid evidence-backed interview.",
        })


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def llm():
    return ScriptedLLM()


@pytest.fixture
def engine(db, llm):
    ProfileRepository.create(
        db,
        name="Rishi",
        target_role="Full Stack Developer",
        education="Computer Science, B.Tech",
        career_goal="Senior Engineer at a tech company",
        interview_weaknesses=["behavioral questions", "pressure handling"],
    )
    return InterviewEngine(db=db, llm=llm)


def test_start_creates_session_without_llm_call(engine, llm):
    result = engine.start_session(difficulty=3)
    assert result["session_id"] is not None
    assert result["phase"] == "recruiter_screen"
    assert result["difficulty"] == 3
    assert result["opening_message"]
    assert llm.calls == []


def test_start_retains_profile_compatibility_context(engine):
    engine.start_session()
    assert "Rishi" in engine._context.system_prompt
    assert "Full Stack Developer" in engine._context.system_prompt
    assert "behavioral questions" in engine._context.system_prompt


def test_send_message_returns_structured_adaptive_response(engine, llm):
    engine.start_session()
    result = engine.send_message("I built a web app using React and Python with measurable customer impact.", client_turn_id="structured-1")
    assert result["response_text"].endswith("?")
    assert result["turn_count"] == 1
    assert result["recommended_action"] == "advance"
    assert len(llm.calls) == 1


def test_answer_quality_controls_probe_vs_advance(db):
    weak_llm = ScriptedLLM(status="INFERRED", action="probe", signal="lower")
    engine = InterviewEngine(db, weak_llm)
    engine.start({
        "interview_type": "technical", "role_family": "software", "target_role": "Backend Engineer",
        "seniority": "mid", "duration": 20, "difficulty": 3,
    })
    original_competency = engine.current_competency
    result = engine.send_message("I used Python.", client_turn_id="quality-1")
    assert result["recommended_action"] == "probe"
    assert engine.current_competency == original_competency
    assert result["difficulty"] == 2


def test_transcript_records_phase(engine):
    engine.start_session()
    engine.send_message("I owned a launch and measured the resulting customer adoption.", client_turn_id="transcript-1")
    assert all("phase" in entry for entry in engine.get_transcript())


def test_end_session_returns_strict_report_after_required_evidence(engine):
    engine.start_session()
    engine.send_message(LONG_SPEECH, metrics_override={"duration_seconds": 90}, client_turn_id="end-1")
    engine.send_message(LONG_SPEECH, metrics_override={"duration_seconds": 90}, client_turn_id="end-2")
    result = engine.end_session()
    assert result["session_id"] is not None
    assert result["mode"] == "interview"
    assert result["metrics"]["duration_seconds"] == 180
    assert set(result["category_scores"]) == set(ADAPTIVE_INTERVIEW_CATEGORIES)


def test_legacy_phase_catalog_remains_import_compatible():
    assert len(INTERVIEW_PHASES) == 8
    assert all(phase in PHASE_INSTRUCTIONS for phase in INTERVIEW_PHASES)
