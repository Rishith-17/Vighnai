"""Regression coverage for strict report and completion integrity."""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import main
from app.database import Base, get_db
from app.dialogue_persistence import SQLDialoguePersistence, dialogue_persistence_factory
from app.engines.conversation import ConversationEngine
from app.engines.fundamentals import FundamentalsEngine
from app.engines.presentation import PresentationEngine
from app.engines.project_defense import ProjectDefenseEngine, ProjectDefenseStateError
from app.engines.resume_interview import ResumeInterviewEngine
from app.engines.social import SocialEngine
from app.engines.strict_scorer import ScoreValidationError
from app.models import Mistake, SessionSummary, SkillScore
from app.repositories import (
    AdaptiveInterviewStateRepository,
    DocumentArtifactRepository,
    SessionEvidenceError,
    SessionRepository,
    SkillScoreRepository,
    StrictReportRepository,
    SummaryRepository,
)
from app.routes import conversation as conversation_route


class IntegrityLLM:
    def chat(self, context, user_message, max_tokens=None, temperature=None):
        return "Please tell me more about that."

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        low = prompt.lower()
        if "presentation coach preparing" in low:
            return json.dumps({"focus_points": ["Be clear"], "opening_tip": "Start clearly.", "estimated_minutes": 2, "encouragement": "You can do this."})
        if "hiring manager preparing" in low:
            return json.dumps({
                "candidate_name": "Asha", "target_role": "Engineer", "key_skills": ["Python"],
                "notable_projects": ["API"], "experience_highlights": ["Acme"],
                "areas_to_probe": ["Scale"], "opening_question": "Tell me about your API work.",
            })
        if "strict but supportive english speaking coach" in low:
            categories = {"grammar": 55, "pronunciation": 60, "pace": 58, "fluency": 52, "vocabulary": 57, "clarity": 59}
        elif "strict presentation coach" in low:
            categories = {
                "structure": 60, "clarity": 58, "delivery_confidence": 55, "grammar": 57,
                "pronunciation": 58, "pace": 60, "filler_control": 55, "slide_coverage": 62,
                "engagement": 56, "qa_handling": 49,
            }
        else:
            categories = {}
        return json.dumps({
            "category_scores": categories, "overall_score": 57,
            "top_actions": ["Use concrete examples", "Pause between points", "Finish clearly"],
            "strengths": ["Clear core message"], "confidence_note": "Keep your pace steady.",
            "summary": "Evidence-backed practice assessment.",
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


def _presentation_artifact(db):
    return DocumentArtifactRepository.create(
        db,
        doc_type="presentation",
        filename="deck.pptx",
        parsed_content={"filename": "deck.pptx", "slides": [{"index": 1, "title": "Intro", "bullets": ["Problem"], "notes": "", "text": "Problem"}]},
    )


def _resume_artifact(db):
    return DocumentArtifactRepository.create(
        db,
        doc_type="resume",
        filename="resume.txt",
        parsed_content={"full_text": "Asha\nBackend engineer\nBuilt an API with Python.", "sections": {}},
    )


def test_empty_specialized_attempts_stay_active_and_unreportable(db):
    llm = IntegrityLLM()
    presentation = PresentationEngine(db, llm=llm)
    presentation.start_from_document(_presentation_artifact(db).id)

    resume = ResumeInterviewEngine(db, llm=llm)
    resume.start_from_resume(_resume_artifact(db).id)

    fundamentals = FundamentalsEngine(db, llm=llm)
    fundamentals.start_session()

    social = SocialEngine(db, llm=llm)
    social.start_roleplay()

    defense = ProjectDefenseEngine(db, llm=llm)
    defense.start({"title": "PayFlow", "problem": "Slow payments", "solution": "An API"})

    for engine, finish in [
        (presentation, presentation.finish),
        (resume, resume.end),
        (fundamentals, fundamentals.finish),
        (social, social.end),
        (defense, defense.finish),
    ]:
        with pytest.raises((ScoreValidationError, SessionEvidenceError, ProjectDefenseStateError)):
            finish()
        session = SessionRepository.get(db, engine.session_id)
        assert session.status == "active"
        assert StrictReportRepository.get_by_session(db, engine.session_id) is None

    assert SessionRepository.get_completed_counts(db) == {}


from tests._evidence import LONG_SPEECH


def test_valid_attempt_completes_only_after_a_report_is_persisted(db):
    engine = FundamentalsEngine(db, llm=IntegrityLLM())
    engine.start_session()
    engine.add_speech(LONG_SPEECH)

    report = engine.finish()
    session = SessionRepository.get(db, engine.session_id)

    assert report["overall_score"] == 56.2
    assert report["category_scores"]["pronunciation"] is None
    assert StrictReportRepository.get_by_session(db, engine.session_id) is not None
    assert session.status == "completed"
    assert SessionRepository.get_completed_counts(db)["fundamentals"] == 1


def test_skipped_presentation_qa_is_null_and_creates_no_skill_score(db):
    engine = PresentationEngine(db, llm=IntegrityLLM())
    engine.start_from_document(_presentation_artifact(db).id)
    engine.add_delivery(LONG_SPEECH)

    report = engine.finish()
    stored = StrictReportRepository.get_by_session(db, engine.session_id)
    skill_names = {score.skill_name for score in SkillScoreRepository.get_all_latest(db)}

    assert report["category_scores"]["qa_handling"] is None
    assert stored.category_scores["qa_handling"] is None
    assert "qa_handling" not in skill_names
    assert SessionRepository.get(db, engine.session_id).status == "completed"


@pytest.fixture()
def api_client(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    def override_db():
        session = TestingSession()
        try:
            yield session
        finally:
            session.close()

    original_init = conversation_route.ConversationEngine.__init__
    monkeypatch.setattr(
        conversation_route.ConversationEngine,
        "__init__",
        lambda self, db, llm=None: original_init(self, db, llm=IntegrityLLM()),
    )

    def override_dialogue_factory():
        session = TestingSession()
        try:
            yield lambda mode: SQLDialoguePersistence(session, mode)
        finally:
            session.close()

    main.app.dependency_overrides[get_db] = override_db
    main.app.dependency_overrides[dialogue_persistence_factory] = override_dialogue_factory
    try:
        with TestClient(main.app) as client:
            yield client, TestingSession
    finally:
        main.app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def test_assistant_opening_cannot_complete_or_generate_generic_feedback(api_client):
    client, TestingSession = api_client
    started = client.post("/api/conversation/start", json={"mode": "conversation", "topic": "work"})
    assert started.status_code == 200, started.text
    session_id = started.json()["session_id"]

    ended = client.post(f"/api/conversation/{session_id}/end")
    assert ended.status_code == 422
    assert "meaningful participant speech" in ended.json()["detail"]

    feedback = client.post(f"/api/feedback/{session_id}/analyze")
    assert feedback.status_code == 422

    with TestingSession() as db:
        session = SessionRepository.get(db, session_id)
        assert session.status == "abandoned"
        assert SummaryRepository.get_by_session(db, session_id) is None
        assert SessionRepository.get_completed_counts(db) == {}


def test_single_greeting_is_too_short_to_complete_or_report(db):
    """A meaningful but tiny utterance ('Hello') must not produce a report."""
    from app.repositories import (
        SessionEvidenceError,
        has_meaningful_participant_evidence,
        has_sufficient_participant_substance,
    )

    transcript = [
        {"role": "assistant", "text": "Hi there! How is your day going?"},
        {"role": "user", "text": "Hello."},
    ]

    # It has evidence (so it isn't "empty"), but not enough substance to judge.
    assert has_meaningful_participant_evidence(transcript) is True
    assert has_sufficient_participant_substance(transcript) is False

    session = SessionRepository.create(db, session_type="conversation", topic="work")
    with pytest.raises(SessionEvidenceError, match="speak for a little longer"):
        SessionRepository.complete(db, session.id, transcript)

    assert SessionRepository.get(db, session.id).status == "active"
    assert SessionRepository.get_completed_counts(db) == {}


def test_legacy_conversation_routes_cannot_mutate_mulaqat_sessions(api_client):
    client, TestingSession = api_client
    with TestingSession() as db:
        interview = SessionRepository.create(
            db,
            session_type="interview",
            topic="Adaptive Mulaqat",
        )
        session_id = interview.id

    # The legacy unowned session router has been removed entirely: it allowed
    # any authenticated caller to abandon another owner's session by ID.
    legacy_session_start = client.post(
        "/api/session/start",
        json={"mode": "interview", "topic": "legacy"},
    )
    assert legacy_session_start.status_code == 404

    legacy_start = client.post(
        "/api/conversation/start",
        json={"mode": "interview", "topic": "legacy"},
    )
    assert legacy_start.status_code == 422

    # Dialogue routes resolve only their own modes, so a Mulaqat session is
    # indistinguishable from one that does not exist and can never be mutated.
    legacy_message = client.post(
        "/api/conversation/message",
        data={
            "session_id": str(session_id),
            "client_turn_id": "legacy-turn",
            "mode": "conversation",
        },
        files={"audio": ("clip.webm", b"audio", "audio/webm")},
    )
    assert legacy_message.status_code == 404
    assert client.post(f"/api/conversation/{session_id}/end").status_code == 404
    assert client.post(f"/api/conversation/{session_id}/abandon").status_code == 404

    with TestingSession() as db:
        assert SessionRepository.get(db, session_id).status == "active"


def test_generic_feedback_cannot_reanalyze_completed_mulaqat(api_client):
    client, TestingSession = api_client
    with TestingSession() as db:
        session = SessionRepository.create(
            db,
            session_type="interview",
            topic="Capability-protected Mulaqat",
        )
        session.status = "completed"
        session.transcript = [{"role": "user", "text": LONG_SPEECH}]
        db.commit()
        AdaptiveInterviewStateRepository.create(
            db,
            session.id,
            access_token_hash="protected",
            transcript=session.transcript,
        )
        session_id = session.id
        baseline = {
            "summaries": db.query(SessionSummary).count(),
            "scores": db.query(SkillScore).count(),
            "mistakes": db.query(Mistake).count(),
        }

    # Feedback resolves only free-form dialogue modes, so a scored Mulaqat
    # session is structurally unreachable rather than merely rejected.
    analyzed = client.post(f"/api/feedback/{session_id}/analyze")
    fetched = client.get(f"/api/feedback/{session_id}")
    assert analyzed.status_code == 404
    assert fetched.status_code == 404

    with TestingSession() as db:
        assert SummaryRepository.get_by_session(db, session_id) is None
        assert db.query(SessionSummary).count() == baseline["summaries"]
        assert db.query(SkillScore).count() == baseline["scores"]
        assert db.query(Mistake).count() == baseline["mistakes"]
