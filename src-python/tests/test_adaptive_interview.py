"""Targeted acceptance tests for the Mulaqat-only adaptive interview backend."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.engines.interview import InterviewEngine, InterviewStateError
from app.engines.strict_scorer import ADAPTIVE_INTERVIEW_CATEGORIES
from app.interview_blueprint import (
    FORMAT_ROUNDS,
    INTERVIEW_TYPES,
    ROLE_COMPETENCIES,
    ROLE_FAMILIES,
    build_interview_blueprint,
    validate_setup,
)
from app.interview_persistence import SQLInterviewPersistence, get_interview_persistence
from app.models import AdaptiveInterviewTurn, DocumentArtifact, Session, SkillScore, StrictReport
from app.repositories import AdaptiveInterviewStateRepository, SessionRepository, StrictReportRepository
from app.routes import interview as interview_routes
from tests._evidence import LONG_SPEECH


BASE_SETUP = {
    "interview_type": "behavioral",
    "role_family": "software",
    "target_role": "Backend Engineer",
    "seniority": "mid",
    "duration": 20,
    "difficulty": 3,
    "job_description": "Build reliable APIs and collaborate across teams.",
}


class AdaptiveFakeLLM:
    def __init__(self, decisions=None):
        self.decisions = list(decisions or [])
        self.application_calls = 0
        self.scoring_calls = 0

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        if "MULAQAT_ADAPTIVE_DECISION_V1" in prompt:
            self.application_calls += 1
            if self.decisions:
                decision = self.decisions.pop(0)
                if isinstance(decision, str):
                    return decision
                status = decision.get("status", "OBSERVED")
                action = decision.get("action", "advance")
                signal = decision.get("signal", "steady")
            else:
                status, action, signal = "OBSERVED", "advance", "steady"
            competency = prompt.split("CURRENT COMPETENCY: ", 1)[1].splitlines()[0]
            return json.dumps({
                "answer_summary": "The answer supplied evidence.",
                "evidence_updates": [{"competency": competency, "status": status, "note": "Grounded in the answer."}],
                "recommended_action": action,
                "difficulty_signal": signal,
                "spoken_question": "What specific evidence supports your next decision?",
            })
        self.scoring_calls += 1
        return json.dumps({
            "category_scores": {key: 68 for key in ADAPTIVE_INTERVIEW_CATEGORIES},
            "overall_score": 68,
            "top_actions": ["Quantify outcomes", "Explain trade-offs", "Use tighter structure"],
            "strengths": ["Relevant experience"],
            "confidence_note": "State your decision before the supporting detail.",
            "summary": "The interview showed relevant experience with room for more specificity.",
        })


@pytest.fixture
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


@pytest.mark.parametrize("interview_type", INTERVIEW_TYPES)
def test_all_formats_build_deterministically(interview_type):
    setup = {**BASE_SETUP, "interview_type": interview_type}
    first = build_interview_blueprint(setup)
    second = build_interview_blueprint(setup)
    assert first.to_dict() == second.to_dict()
    assert tuple(round_.id for round_ in first.rounds) == FORMAT_ROUNDS[interview_type]
    assert all(round_.turn_budget >= 1 and round_.max_probes >= 1 for round_ in first.rounds)
    assert first.spoken_only is True
    if interview_type == "system_design":
        assert "no coding" in first.rounds[0].label.lower()


@pytest.mark.parametrize("role_family", ROLE_FAMILIES)
def test_all_role_families_have_catalog_objectives(role_family):
    blueprint = build_interview_blueprint({**BASE_SETUP, "role_family": role_family})
    assert blueprint.role_competencies == ROLE_COMPETENCIES[role_family]
    assert blueprint.rounds[0].objectives[0] in ROLE_COMPETENCIES[role_family]


def test_setup_validation_and_full_minimum():
    with pytest.raises(ValueError, match="at least 20"):
        validate_setup({**BASE_SETUP, "interview_type": "full", "duration": 10})
    with pytest.raises(ValueError, match="job_description"):
        validate_setup({**BASE_SETUP, "job_description": "x" * 6001})
    with pytest.raises(ValueError, match="Difficulty"):
        validate_setup({**BASE_SETUP, "difficulty": 6})


def test_one_call_per_answer_and_invalid_json_has_no_repair_call(db):
    llm = AdaptiveFakeLLM(decisions=["not-json"])
    engine = InterviewEngine(db, llm)
    start = engine.start(BASE_SETUP)
    assert llm.application_calls == 0
    result = engine.send_message("This is too brief for direct evidence.", client_turn_id="invalid-json-1")
    assert llm.application_calls == 1
    assert result["response_text"].endswith("?")
    state = AdaptiveInterviewStateRepository.get(db, start["session_id"])
    assert state.usage["fallback_count"] == 1
    assert state.usage["application_llm_calls"] == 1


def test_answer_dependent_decision_and_difficulty_are_code_owned(db):
    llm = AdaptiveFakeLLM(decisions=[
        {"status": "INFERRED", "action": "probe", "signal": "lower"},
        {"status": "OBSERVED", "action": "advance", "signal": "raise"},
    ])
    engine = InterviewEngine(db, llm)
    engine.start(BASE_SETUP)
    first_competency = engine.current_competency
    first = engine.send_message("I helped the team with a project.", client_turn_id="decision-1")
    assert first["recommended_action"] == "probe"
    assert first["difficulty"] == 2
    assert engine.current_competency == first_competency
    second = engine.send_message("I owned the release, reduced failures by thirty percent, and verified the result with production metrics.", client_turn_id="decision-2")
    assert second["recommended_action"] == "advance"
    assert second["difficulty"] == 3
    assert engine.current_competency != first_competency


def test_durable_recovery_and_duplicate_turn_replay(db):
    llm = AdaptiveFakeLLM()
    first_engine = InterviewEngine(db, llm)
    session_id = first_engine.start(BASE_SETUP)["session_id"]
    original = first_engine.send_message("I owned a launch and measured customer adoption.", client_turn_id="turn-1")
    transcript_size = len(first_engine.get_transcript())

    recovered = InterviewEngine.rehydrate(db, session_id, llm=llm)
    assert recovered.get_state()["orchestrator"]["turn_count"] == 1
    duplicate = recovered.send_message("I owned a launch and measured customer adoption.", client_turn_id="turn-1")
    assert duplicate == original
    assert len(recovered.get_transcript()) == transcript_size
    assert llm.application_calls == 1
    turn = db.query(AdaptiveInterviewTurn).filter_by(
        session_id=session_id, client_turn_id="turn-1"
    ).one()
    assert turn.status == "completed"
    assert turn.attempt_count == 1
    with pytest.raises(InterviewStateError, match="different candidate answer"):
        recovered.send_message("This is a different answer.", client_turn_id="turn-1")


def test_rehydrate_never_creates_shadow_session(db):
    before = db.query(SessionRepository.get(db, 1).__class__).count() if SessionRepository.get(db, 1) else 0
    with pytest.raises(InterviewStateError, match="not found"):
        InterviewEngine.rehydrate(db, 999, llm=AdaptiveFakeLLM())
    from app.models import Session
    assert db.query(Session).count() == before


def _two_observed_answers(engine):
    engine.send_message(LONG_SPEECH, metrics_override={"duration_seconds": 90}, client_turn_id="observed-1")
    engine.send_message(LONG_SPEECH, metrics_override={"duration_seconds": 90}, client_turn_id="observed-2")


def test_completion_requires_words_duration_and_two_observed_competencies(db):
    llm = AdaptiveFakeLLM()
    engine = InterviewEngine(db, llm)
    session_id = engine.start(BASE_SETUP)["session_id"]
    engine.send_message(LONG_SPEECH, metrics_override={"duration_seconds": 180}, client_turn_id="evidence-1")
    with pytest.raises(ValueError, match="two competencies"):
        engine.end()
    assert StrictReportRepository.get_by_session(db, session_id) is None
    assert SessionRepository.get(db, session_id).status == "active"

    second = InterviewEngine(db, AdaptiveFakeLLM())
    second_id = second.start(BASE_SETUP)["session_id"]
    second.send_message(LONG_SPEECH, metrics_override={"duration_seconds": 80}, client_turn_id="short-1")
    second.send_message(LONG_SPEECH, metrics_override={"duration_seconds": 80}, client_turn_id="short-2")
    with pytest.raises(ValueError, match="180 seconds"):
        second.end()
    assert StrictReportRepository.get_by_session(db, second_id) is None


def test_successful_end_is_idempotent_and_progress_compatible(db):
    llm = AdaptiveFakeLLM()
    engine = InterviewEngine(db, llm)
    session_id = engine.start(BASE_SETUP)["session_id"]
    _two_observed_answers(engine)
    first = engine.end()
    recovered = InterviewEngine.rehydrate(db, session_id, llm=llm)
    second = recovered.end()

    assert first == second
    assert first["mode"] == "interview"
    assert set(first["category_scores"]) == set(ADAPTIVE_INTERVIEW_CATEGORIES)
    assert first["metrics"]["duration_seconds"] == 180
    assert db.query(StrictReport).filter(StrictReport.session_id == session_id).count() == 1
    scores = db.query(SkillScore).filter(SkillScore.session_id == session_id).all()
    assert scores and all(score.category == "interview" for score in scores)
    assert any(score.skill_name == "interview_overall" for score in scores)
    assert llm.scoring_calls == 1
    assert SessionRepository.get(db, session_id).status == "completed"


def test_full_interview_requires_every_round_represented(db):
    llm = AdaptiveFakeLLM()
    engine = InterviewEngine(db, llm)
    setup = {**BASE_SETUP, "interview_type": "full"}
    session_id = engine.start(setup)["session_id"]
    engine.send_message(LONG_SPEECH, metrics_override={"duration_seconds": 180}, client_turn_id="evidence-1")
    with pytest.raises(ValueError, match="Every blueprint round"):
        engine.end()
    assert StrictReportRepository.get_by_session(db, session_id) is None


def test_abandon_is_idempotent_and_never_reportable(db):
    engine = InterviewEngine(db, AdaptiveFakeLLM())
    session_id = engine.start(BASE_SETUP)["session_id"]
    first = engine.abandon()
    second = InterviewEngine.rehydrate(db, session_id, llm=AdaptiveFakeLLM()).abandon()
    assert first == second == {"session_id": session_id, "status": "abandoned", "report": None}
    assert StrictReportRepository.get_by_session(db, session_id) is None
    assert SessionRepository.get_completed_counts(db).get("interview", 0) == 0


def _persistence_override(session_factory):
    def dependency():
        session = session_factory()
        try:
            yield SQLInterviewPersistence(session)
        finally:
            session.close()

    return dependency


def test_route_silence_preserves_state_and_frontend_tts_contract(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(bind=engine)
    app = FastAPI()
    app.include_router(interview_routes.router)

    def override_db():
        session = TestingSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_interview_persistence] = _persistence_override(TestingSession)
    interview_routes._active_engines.clear()
    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", lambda *_args, **_kwargs: None)

    async def silent_transcribe(*_args, **_kwargs):
        return "..."

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", silent_transcribe)
    client = TestClient(app)
    started = client.post("/api/interview/start", json=BASE_SETUP)
    assert started.status_code == 200
    token = started.json()["access_token"]
    session_id = started.json()["session_id"]
    response = client.post(
        "/api/interview/message",
        data={"session_id": str(session_id), "client_turn_id": "silent-1", "access_token": token},
        files={"audio": ("silence.webm", b"not-empty", "audio/webm")},
    )
    assert response.status_code == 200
    assert response.json() == {"user_text": "", "response_text": "", "audio_base64": ""}
    state = client.get(
        f"/api/interview/{session_id}/state",
        headers={"X-Session-Capability": f"{token}"},
    ).json()
    assert state["turn_count"] == 0
    assert len(state["transcript"]) == 1
    interview_routes._active_engines.clear()


@pytest.fixture
def interview_api():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    TestingSession = sessionmaker(bind=engine)
    app = FastAPI()
    app.include_router(interview_routes.router)

    def override_db():
        session = TestingSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_interview_persistence] = _persistence_override(TestingSession)
    interview_routes._active_engines.clear()
    try:
        with TestClient(app) as client:
            yield client, TestingSession
    finally:
        interview_routes._active_engines.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _start_api(client):
    response = client.post("/api/interview/start", json=BASE_SETUP)
    assert response.status_code == 200, response.text
    payload = response.json()
    return payload, {"X-Session-Capability": f"{payload['access_token']}"}


def test_capability_token_is_hashed_required_and_public_state_is_safe(interview_api):
    client, TestingSession = interview_api
    started, headers = _start_api(client)
    session_id = started["session_id"]

    assert client.get(f"/api/interview/{session_id}/state").status_code == 403
    assert client.post(f"/api/interview/{session_id}/end").status_code == 403
    assert client.post(f"/api/interview/{session_id}/abandon").status_code == 403
    # The legacy cross-owner session endpoint no longer exists at all.
    assert client.post(f"/api/session/{session_id}/end").status_code == 404
    assert client.post(
        "/api/interview/message",
        data={"session_id": str(session_id), "client_turn_id": "denied-1"},
        files={"audio": ("clip.webm", b"audio", "audio/webm")},
    ).status_code == 403
    other, _other_headers = _start_api(client)
    assert client.get(
        f"/api/interview/{session_id}/state",
        headers={"X-Session-Capability": f"{other['access_token']}"},
    ).status_code == 403
    assert client.get(
        f"/api/interview/{session_id}/state",
        headers={"X-Session-Capability": "wrong-token"},
    ).status_code == 403
    assert client.get("/api/interview/999999/state").status_code == 404

    response = client.get(f"/api/interview/{session_id}/state", headers=headers)
    assert response.status_code == 200
    state = response.json()
    assert set(state) == {
        "session_id", "status", "current_round", "current_round_label",
        "current_competency", "turn_count", "difficulty", "is_closing",
        "blueprint_progress", "transcript",
    }
    serialized = json.dumps(state)
    assert BASE_SETUP["job_description"] not in serialized
    assert all(set(item) == {"role", "text", "timestamp", "round"} for item in state["transcript"])
    for forbidden in ("config", "evidence", "usage", "orchestrator", "competency", "notes"):
        assert f'"{forbidden}"' not in serialized

    with TestingSession() as session:
        stored = AdaptiveInterviewStateRepository.get(session, session_id)
        assert stored.access_token_hash
        assert stored.access_token_hash != started["access_token"]
        assert started["access_token"] not in json.dumps(stored.config)


def test_audio_limit_and_type_validation_happen_before_transcription(interview_api, monkeypatch):
    client, _ = interview_api
    started, _headers = _start_api(client)
    session_id = started["session_id"]
    token = started["access_token"]
    calls = {"count": 0}

    async def transcribe(*_args, **_kwargs):
        calls["count"] += 1
        return "meaningful answer"

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", transcribe)
    monkeypatch.setattr(interview_routes.settings, "interview_max_audio_bytes", 8)

    def post_audio(filename, body, content_type):
        return client.post(
            "/api/interview/message",
            data={
                "session_id": str(session_id),
                "client_turn_id": "upload-check",
                "access_token": token,
            },
            files={"audio": (filename, body, content_type)},
        )

    assert post_audio("clip.exe", b"1234", "application/octet-stream").status_code == 400
    assert post_audio("clip.webm", b"1234", "audio/mpeg").status_code == 400
    assert post_audio("clip.webm", b"123456789", "audio/webm").status_code == 413
    assert calls["count"] == 0


def test_resume_reference_does_not_reassign_existing_artifact(db):
    owner = SessionRepository.create(db, session_type="resume_interview", topic="Original")
    artifact = DocumentArtifact(
        session_id=owner.id,
        doc_type="resume",
        filename="resume.txt",
        parsed_content={"full_text": "Backend engineer with durable systems experience."},
    )
    db.add(artifact)
    db.commit()
    db.refresh(artifact)

    engine = InterviewEngine(db, AdaptiveFakeLLM())
    engine.start({**BASE_SETUP, "resume_artifact_id": artifact.id})
    db.refresh(artifact)
    assert artifact.session_id == owner.id


def test_required_bounded_turn_id_and_lifecycle_http_statuses(interview_api, monkeypatch):
    client, _ = interview_api
    started, headers = _start_api(client)
    session_id = started["session_id"]
    token = started["access_token"]

    insufficient = client.post(f"/api/interview/{session_id}/end", headers=headers)
    assert insufficient.status_code == 422
    abandoned = client.post(f"/api/interview/{session_id}/abandon", headers=headers)
    assert abandoned.status_code == 200
    assert client.post(f"/api/interview/{session_id}/end", headers=headers).status_code == 409

    async def meaningful(*_args, **_kwargs):
        return "This is a meaningful candidate response."

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", meaningful)
    after_abandon = client.post(
        "/api/interview/message",
        data={"session_id": str(session_id), "client_turn_id": "after-abandon", "access_token": token},
        files={"audio": ("clip.webm", b"audio", "audio/webm")},
    )
    assert after_abandon.status_code == 409


def _file_session_factory(tmp_path):
    database = tmp_path / "adaptive-concurrency.db"
    engine = create_engine(
        f"sqlite:///{database}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine)


class SlowAdaptiveFakeLLM(AdaptiveFakeLLM):
    def __init__(self, delay=0.12):
        super().__init__()
        self.delay = delay
        self._lock = threading.Lock()

    def single_prompt(self, *args, **kwargs):
        with self._lock:
            time.sleep(self.delay)
            return super().single_prompt(*args, **kwargs)


def test_concurrent_duplicate_and_distinct_turns_are_serialized(tmp_path):
    sql_engine, SessionFactory = _file_session_factory(tmp_path)
    llm = SlowAdaptiveFakeLLM()
    with SessionFactory() as session:
        session_id = InterviewEngine(session, llm).start(BASE_SETUP)["session_id"]

    def send(turn_id):
        with SessionFactory() as session:
            engine = InterviewEngine.rehydrate(session, session_id, llm=llm)
            return engine.send_message(
                "I owned a launch and measured customer adoption.",
                client_turn_id=turn_id,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        duplicate_results = list(pool.map(lambda _index: send("same-turn"), range(2)))
    assert duplicate_results[0] == duplicate_results[1]
    assert llm.application_calls == 1

    with ThreadPoolExecutor(max_workers=2) as pool:
        distinct_results = list(pool.map(send, ("different-a", "different-b")))
    assert {result["turn_count"] for result in distinct_results} == {2, 3}
    assert llm.application_calls == 3
    with SessionFactory() as session:
        recovered = InterviewEngine.rehydrate(session, session_id, llm=llm)
        assert recovered.get_state()["orchestrator"]["turn_count"] == 3
        assert session.query(AdaptiveInterviewTurn).filter_by(session_id=session_id).count() == 3
    sql_engine.dispose()


def test_concurrent_end_scores_once_and_failure_retry_is_atomic(tmp_path, monkeypatch):
    from app import adaptive_interview_store as store

    monkeypatch.setattr(store, "FINALIZATION_LEASE_SECONDS", 0.15)
    sql_engine, SessionFactory = _file_session_factory(tmp_path)
    llm = SlowAdaptiveFakeLLM(delay=0.4)
    with SessionFactory() as session:
        engine = InterviewEngine(session, llm)
        session_id = engine.start(BASE_SETUP)["session_id"]
        _two_observed_answers(engine)

    def finish():
        with SessionFactory() as session:
            return InterviewEngine.rehydrate(session, session_id, llm=llm).end()

    with ThreadPoolExecutor(max_workers=2) as pool:
        reports = list(pool.map(lambda _index: finish(), range(2)))
    assert reports[0] == reports[1]
    assert llm.scoring_calls == 1
    with SessionFactory() as session:
        assert session.query(StrictReport).filter_by(session_id=session_id).count() == 1
        scores = session.query(SkillScore).filter_by(session_id=session_id).all()
        assert len(scores) == len(ADAPTIVE_INTERVIEW_CATEGORIES) + 1
        assert SessionRepository.get(session, session_id).status == "completed"

    # A separate eligible session fails before the atomic commit, remains active,
    # and can be retried without any misleading partial report/progress state.
    retry_llm = AdaptiveFakeLLM()
    with SessionFactory() as session:
        retry_engine = InterviewEngine(session, retry_llm)
        retry_id = retry_engine.start(BASE_SETUP)["session_id"]
        _two_observed_answers(retry_engine)
        real_finalize = __import__(
            "app.engines.interview", fromlist=["finalize_interview"]
        ).finalize_interview
        failures = {"remaining": 1}

        def fail_once(*args, **kwargs):
            if failures["remaining"]:
                failures["remaining"] -= 1
                raise RuntimeError("injected finalization failure")
            return real_finalize(*args, **kwargs)

        monkeypatch.setattr("app.engines.interview.finalize_interview", fail_once)
        with pytest.raises(RuntimeError, match="injected"):
            retry_engine.end()
        assert SessionRepository.get(session, retry_id).status == "active"
        assert session.query(StrictReport).filter_by(session_id=retry_id).count() == 0
        assert session.query(SkillScore).filter_by(session_id=retry_id).count() == 0
        completed = InterviewEngine.rehydrate(session, retry_id, llm=retry_llm).end()
        assert completed["mode"] == "interview"
        assert retry_llm.scoring_calls == 1
        assert SessionRepository.get(session, retry_id).status == "completed"
    sql_engine.dispose()


def test_end_repairs_legacy_partial_report_without_rescoring(db):
    llm = AdaptiveFakeLLM()
    engine = InterviewEngine(db, llm)
    session_id = engine.start(BASE_SETUP)["session_id"]
    _two_observed_answers(engine)
    StrictReportRepository.create(
        db,
        session_id=session_id,
        mode="interview",
        overall_score=64,
        category_scores={key: 64 for key in ADAPTIVE_INTERVIEW_CATEGORIES},
        top_actions=["Repair the missing progress rows"],
        strengths=["Specific examples"],
        confidence_note="Keep the structure concise.",
        summary="Canonical pre-existing report.",
    )
    session = SessionRepository.get(db, session_id)
    session.status = "completed"
    db.commit()

    repaired = InterviewEngine.rehydrate(db, session_id, llm=llm).end()
    assert repaired["overall_score"] == 64
    assert llm.scoring_calls == 0
    assert db.query(StrictReport).filter_by(session_id=session_id).count() == 1
    assert db.query(SkillScore).filter_by(session_id=session_id).count() == len(ADAPTIVE_INTERVIEW_CATEGORIES) + 1
    state = AdaptiveInterviewStateRepository.get(db, session_id)
    assert state.final_report == repaired
    assert state.finalization_status == "completed"


def test_sqlite_upgrade_adds_claim_columns_and_report_uniqueness(tmp_path, monkeypatch):
    from app import init_db

    legacy_engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    with legacy_engine.begin() as connection:
        connection.execute(text(
            "CREATE TABLE adaptive_interview_states ("
            "id INTEGER PRIMARY KEY, session_id INTEGER UNIQUE NOT NULL, "
            "schema_version INTEGER NOT NULL DEFAULT 1)"
        ))
        connection.execute(text(
            "CREATE TABLE strict_reports ("
            "id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL, mode VARCHAR(30) NOT NULL)"
        ))
        connection.execute(text(
            "INSERT INTO strict_reports(id, session_id, mode) VALUES "
            "(1, 7, 'interview'), (2, 7, 'interview')"
        ))
    monkeypatch.setattr(init_db, "engine", legacy_engine)
    init_db._upgrade_sqlite_schema()
    init_db._upgrade_sqlite_schema()

    columns = {item["name"] for item in inspect(legacy_engine).get_columns("adaptive_interview_states")}
    assert {
        "access_token_hash", "state_version", "operation_kind", "operation_token",
        "operation_expires_at", "finalization_status", "finalization_payload",
    }.issubset(columns)
    with legacy_engine.begin() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM strict_reports")).scalar_one() == 1
        with pytest.raises(Exception):
            connection.execute(text(
                "INSERT INTO strict_reports(id, session_id, mode) VALUES (3, 7, 'interview')"
            ))
    legacy_engine.dispose()


def test_turn_heartbeat_prevents_takeover_during_slow_evaluation(tmp_path, monkeypatch):
    from app import adaptive_interview_store as store

    monkeypatch.setattr(store, "TURN_LEASE_SECONDS", 0.15)
    sql_engine, SessionFactory = _file_session_factory(tmp_path)
    llm = SlowAdaptiveFakeLLM(delay=0.4)
    with SessionFactory() as session:
        session_id = InterviewEngine(session, llm).start(BASE_SETUP)["session_id"]

    def send_duplicate():
        with SessionFactory() as session:
            return InterviewEngine.rehydrate(session, session_id, llm=llm).send_message(
                "I owned a launch and measured customer adoption.",
                client_turn_id="slow-same-turn",
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _index: send_duplicate(), range(2)))
    assert results[0] == results[1]
    assert llm.application_calls == 1
    sql_engine.dispose()


def test_full_interview_requires_observed_evidence_in_every_round(db):
    setup = {**BASE_SETUP, "interview_type": "full"}
    blueprint = build_interview_blueprint(setup)
    llm = AdaptiveFakeLLM([
        {"status": "UNKNOWN", "action": "advance"}
        for _ in range(blueprint.total_turn_budget)
    ])
    engine = InterviewEngine(db, llm)
    session_id = engine.start(setup)["session_id"]

    for index in range(blueprint.total_turn_budget):
        if engine.get_state()["orchestrator"].get("blueprint_complete"):
            break
        engine.send_message(
            LONG_SPEECH,
            metrics_override={"duration_seconds": 180 if index == 0 else 0},
            client_turn_id=f"unknown-{index}",
        )

    state = engine.get_state()
    assert set(state["orchestrator"]["represented_rounds"]) == {
        round_.id for round_ in blueprint.rounds
    }
    assert state["orchestrator"].get("observed_rounds", []) == []
    with pytest.raises(ValueError, match="observed evidence"):
        engine.end()
    assert StrictReportRepository.get_by_session(db, session_id) is None


def test_identical_audio_retry_replays_before_second_transcription(interview_api, monkeypatch):
    client, _ = interview_api
    started, _headers = _start_api(client)
    session_id = started["session_id"]
    token = started["access_token"]
    llm = AdaptiveFakeLLM()
    interview_routes._active_engines[session_id].llm = llm
    transcriptions = [
        "I owned the launch, measured adoption, and changed the plan from the evidence.",
        "A different external transcription that must never become canonical.",
    ]
    calls = {"count": 0}

    async def transcribe(*_args, **_kwargs):
        result = transcriptions[calls["count"]]
        calls["count"] += 1
        return result

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", transcribe)
    monkeypatch.setattr(InterviewEngine, "_accumulate_metrics", lambda *_args, **_kwargs: None)

    def send():
        return client.post(
            "/api/interview/message",
            data={
                "session_id": str(session_id),
                "client_turn_id": "stable-audio-turn",
                "access_token": token,
            },
            files={"audio": ("clip.webm", b"identical-audio", "audio/webm")},
        )

    first = send()
    second = send()
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert first.json()["user_text"] == transcriptions[0]
    assert calls["count"] == 1
    assert llm.application_calls == 1


def test_full_round_observation_cannot_be_inherited_from_reused_competency(db):
    setup = {**BASE_SETUP, "interview_type": "full"}
    blueprint = build_interview_blueprint(setup)
    assert blueprint.rounds[0].objectives[0] == blueprint.rounds[-1].objectives[0]
    decisions = [
        {"status": "OBSERVED", "action": "advance"}
        for _ in range(blueprint.total_turn_budget - 1)
    ] + [{"status": "UNKNOWN", "action": "advance"}]
    engine = InterviewEngine(db, AdaptiveFakeLLM(decisions))
    session_id = engine.start(setup)["session_id"]

    for index in range(blueprint.total_turn_budget):
        engine.send_message(
            LONG_SPEECH,
            metrics_override={"duration_seconds": 180 if index == 0 else 0},
            client_turn_id=f"mixed-observation-{index}",
        )

    state = engine.get_state()["orchestrator"]
    assert blueprint.rounds[0].id in state["observed_rounds"]
    assert blueprint.rounds[-1].id not in state["observed_rounds"]
    with pytest.raises(ValueError, match="observed evidence"):
        engine.end()
    assert StrictReportRepository.get_by_session(db, session_id) is None
