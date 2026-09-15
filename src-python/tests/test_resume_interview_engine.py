"""
Tests for the ResumeInterviewEngine — uses a fake LLM.
"""

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Session as SessionModel  # noqa: F401
from app.repositories import DocumentArtifactRepository, StrictReportRepository
from app.engines.resume_interview import ResumeInterviewEngine


class ScriptedLLM:
    """Routes responses by unique prompt phrases and simulates chat()."""

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        low = prompt.lower()
        if "analyzing a resume" in (system_prompt or "").lower() or "hiring manager preparing" in low:
            return json.dumps({
                "candidate_name": "Jane Doe",
                "target_role": "Backend Engineer",
                "key_skills": ["Python", "AWS"],
                "notable_projects": ["Payments API"],
                "experience_highlights": ["Acme Corp 2020-2024"],
                "areas_to_probe": ["Scaling the Payments API"],
                "opening_question": "You built a Payments API at Acme — walk me through your role.",
            })
        # Strict interview scoring
        return json.dumps({
            "category_scores": {
                "resume_relevance": 62, "structure_star": 48, "technical_depth": 55,
                "communication": 60, "grammar": 60, "pronunciation": 60, "pace": 58,
                "confidence": 50, "professionalism": 70,
            },
            "overall_score": 57,
            "top_actions": ["Use STAR", "Add metrics", "Be concise"],
            "strengths": ["Professional tone"],
            "confidence_note": "Lead with outcomes.",
            "summary": "Solid but unstructured answers.",
        })

    def chat(self, context, user_message, max_tokens=None, temperature=None):
        context.add_user_message(user_message)
        reply = "Can you give a concrete example with measurable results?"
        context.add_assistant_message(reply)
        return reply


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


def _make_resume_artifact(db):
    parsed = {
        "filename": "resume.pdf",
        "full_text": "Jane Doe\nExperience\nBackend Engineer at Acme Corp (2020-2024)\nBuilt a Payments API\nSkills\nPython, AWS",
        "sections": {},
    }
    return DocumentArtifactRepository.create(
        db, doc_type="resume", filename="resume.pdf", parsed_content=parsed
    )


def test_start_uses_resume_specific_opening(db):
    artifact = _make_resume_artifact(db)
    engine = ResumeInterviewEngine(db, llm=ScriptedLLM())

    start = engine.start_from_resume(artifact.id)
    assert start["candidate_name"] == "Jane Doe"
    assert start["target_role"] == "Backend Engineer"
    # Opening references a real resume item
    assert "Payments API" in start["opening_message"]
    assert start["phase"] == "introduction"


def test_interview_flow_and_scoring(db):
    artifact = _make_resume_artifact(db)
    engine = ResumeInterviewEngine(db, llm=ScriptedLLM())
    engine.start_from_resume(artifact.id)

    # A few substantive answers advance phases and clear the evidence threshold.
    long_answer = (
        "I led the API design and built the core payments service end to end. "
        "I owned the schema design, the idempotency keys, and the retry logic, "
        "and I worked closely with the platform team to make sure our throughput "
        "targets were met under real production traffic. When we hit database "
        "contention I introduced connection pooling and a read replica, which "
        "brought our latency down substantially and kept the error rate stable. "
        "I also mentored two junior engineers through that migration."
    )
    r1 = engine.send_message(long_answer)
    assert "response_text" in r1
    for _ in range(9):
        engine.send_message(long_answer)
    assert engine.current_phase == "closing"

    report = engine.end()
    assert report["overall_score"] == 57
    assert "resume_relevance" in report["category_scores"]
    assert len(report["top_actions"]) == 3

    stored = StrictReportRepository.get_by_session(db, engine.session_id)
    assert stored is not None
    assert stored.mode == "resume_interview"


def test_wrong_doc_type_raises(db):
    # Presentation artifact passed to resume engine
    art = DocumentArtifactRepository.create(
        db, doc_type="presentation", filename="deck.pptx", parsed_content={"slides": []}
    )
    engine = ResumeInterviewEngine(db, llm=ScriptedLLM())
    with pytest.raises(ValueError):
        engine.start_from_resume(art.id)
