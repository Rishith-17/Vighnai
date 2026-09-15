"""Focused regression coverage for the durable Aadhar/fundamentals upgrade."""

from __future__ import annotations

import json
import logging
import os
import sys
import types
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import init_db
from app.aadhar_persistence import SQLAadharPersistence, get_aadhar_persistence
from app.aadhar_store import durable_evidence
from app.audio_normalization import AudioNormalizationError, normalized_pcm_wav
from app.azure_pronunciation import (
    aggregate_pronunciation,
    assess_wav_file,
    unavailable_pronunciation,
)
from app.config import settings
from app.database import Base, get_db
from app.engines.fundamentals import FundamentalsEngine
from app.models import AadharSection, AadharSessionState, Session, SkillScore, StrictReport, Vocabulary
from app.routes import fundamentals as routes
from app.safe_logging import log_fundamentals
from app.speech_analysis import SpeechMetrics, aggregate_speech_metrics
from tests._evidence import LONG_SPEECH


class FundamentalsLLM:
    def __init__(self):
        self.calls = 0

    def single_prompt(self, *_args, **_kwargs):
        self.calls += 1
        return json.dumps({
            "category_scores": {
                "grammar": 70,
                "pronunciation": 1,
                "pace": 72,
                "fluency": 74,
                "vocabulary": 76,
                "clarity": 78,
            },
            "overall_score": 2,
            "top_actions": ["Use more precise transitions"],
            "strengths": ["Clear structure"],
            "confidence_note": "Keep speaking steadily.",
            "summary": "A grounded assessment.",
            "corrected_examples": [],
            "communication_dimensions": {
                "structure": {"score": 73, "feedback": "The ideas followed a clear sequence."},
                "specificity": {"score": 68, "feedback": "Add one measurable example."},
            },
            "vocabulary_recommendations": [{
                "source_type": "topic_term",
                "original_phrase": "",
                "suggested_term": "measurable outcome",
                "simple_meaning": "a result that can be quantified",
                "relevance": "It fits project discussions.",
                "topic_example": "The launch produced a measurable outcome.",
                "usage_warning": "Use it only when a metric exists.",
            }],
        })


@pytest.fixture()
def api(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionFactory = sessionmaker(bind=engine)
    app = FastAPI()
    app.include_router(routes.router)

    def override_persistence():
        with SessionFactory() as session:
            yield SQLAadharPersistence(session)

    app.dependency_overrides[get_aadhar_persistence] = override_persistence
    routes._active_engines.clear()
    monkeypatch.setattr(settings, "azure_speech_key", "")
    try:
        with TestClient(app) as client:
            yield client, SessionFactory
    finally:
        routes._active_engines.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_speech_and_pronunciation_aggregation_are_evidence_weighted():
    metrics = aggregate_speech_metrics([
        {"duration_seconds": 60, "word_count": 100, "filler_count": 2, "total_pause_seconds": 5},
        {"duration_seconds": 60, "word_count": 140, "filler_count": 2, "total_pause_seconds": 5},
    ]).to_dict()
    assert metrics["words_per_minute"] == 120.0
    assert metrics["filler_rate_per_min"] == 2.0
    assert metrics["speaking_ratio"] == pytest.approx(0.92)
    assert metrics["pace_verdict"] == "good"

    result = aggregate_pronunciation([
        {
            "status": "available", "Accuracy": 50, "Fluency": 60, "Prosody": 70,
            "PronScore": 55, "assessed_phoneme_count": 2, "assessed_word_count": 1,
            "assessed_duration_seconds": 10, "azure_recognition_text": "azure one",
            "difficult_words": [{"word": "architecture"}],
        },
        unavailable_pronunciation("provider_error"),
        {
            "status": "available", "Accuracy": 80, "Fluency": 90, "Prosody": 50,
            "PronScore": 85, "assessed_phoneme_count": 0, "assessed_word_count": 3,
            "assessed_duration_seconds": 30, "azure_recognition_text": "azure two",
            "difficult_words": [{"word": "scalability"}],
        },
    ])
    assert result["Accuracy"] == 68.0
    assert result["Fluency"] == 82.5
    assert result["Prosody"] == 55.0
    assert result["PronScore"] == 73.0
    assert result["accuracy_score"] == 68.0
    assert result["fluency_score"] == 82.5
    assert result["prosody_score"] == 55.0
    assert result["pronunciation_score"] == 73.0
    assert result["assessed_phoneme_count"] == 2
    assert result["assessed_word_count"] == 4


def test_normalization_is_bounded_pcm_and_always_cleans_up(monkeypatch):
    monkeypatch.setattr("app.audio_normalization.shutil.which", lambda _name: "ffmpeg")
    created_dir = {"path": None}

    def fake_run(command, **_kwargs):
        output = command[-1]
        created_dir["path"] = str(Path(output).parent)
        with wave.open(output, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(16000)
            wav_file.writeframes(b"\0\0" * 16000)
        return SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr("app.audio_normalization.subprocess.run", fake_run)
    with normalized_pcm_wav(
        b"webm", src_ext="webm", max_bytes=20, max_seconds=2, timeout_seconds=1
    ) as path:
        assert Path(path).exists()
        with wave.open(path, "rb") as wav_file:
            assert (wav_file.getframerate(), wav_file.getnchannels(), wav_file.getsampwidth()) == (16000, 1, 2)
    assert created_dir["path"] and not Path(created_dir["path"]).exists()
    with pytest.raises(AudioNormalizationError, match="size"):
        with normalized_pcm_wav(
            b"x" * 21, src_ext="webm", max_bytes=20, max_seconds=2, timeout_seconds=1
        ):
            pass


def test_mocked_azure_sdk_uses_unscripted_continuous_configuration(monkeypatch, tmp_path):
    raw = json.dumps({
        "Duration": 20_000_000,
        "NBest": [{
            "Display": "Azure recognized different text",
            "PronunciationAssessment": {
                "AccuracyScore": 81, "FluencyScore": 82,
                "ProsodyScore": 83, "PronScore": 84,
            },
            "Words": [{
                "Word": "architecture",
                "PronunciationAssessment": {"AccuracyScore": 60, "ErrorType": "Mispronunciation"},
                "Phonemes": [{"Phoneme": "aa"}, {"Phoneme": "r"}],
            }],
        }],
    })
    observed = {}

    class Signal:
        def __init__(self):
            self.callbacks = []
        def connect(self, callback):
            self.callbacks.append(callback)

    class Future:
        def get(self):
            return None

    class Recognizer:
        def __init__(self, speech_config, audio_config):
            observed["recognizer"] = (speech_config, audio_config)
            self.recognized = Signal()
            self.session_stopped = Signal()
            self.canceled = Signal()
        def start_continuous_recognition_async(self):
            result = SimpleNamespace(reason="recognized", properties={"json": raw})
            for callback in self.recognized.callbacks:
                callback(SimpleNamespace(result=result))
            for callback in self.session_stopped.callbacks:
                callback(SimpleNamespace())
            return Future()
        def stop_continuous_recognition_async(self):
            return Future()

    class PronunciationConfig:
        def __init__(self, **kwargs):
            observed["pronunciation"] = kwargs
        def enable_prosody_assessment(self):
            observed["prosody"] = True
        def apply_to(self, _recognizer):
            observed["applied"] = True

    fake_sdk = types.ModuleType("azure.cognitiveservices.speech")
    fake_sdk.SpeechConfig = lambda **kwargs: SimpleNamespace(**kwargs)
    fake_sdk.audio = SimpleNamespace(AudioConfig=lambda filename: SimpleNamespace(filename=filename))
    fake_sdk.SpeechRecognizer = Recognizer
    fake_sdk.PronunciationAssessmentConfig = PronunciationConfig
    fake_sdk.PronunciationAssessmentGradingSystem = SimpleNamespace(HundredMark="hundred")
    fake_sdk.PronunciationAssessmentGranularity = SimpleNamespace(Phoneme="phoneme")
    fake_sdk.ResultReason = SimpleNamespace(RecognizedSpeech="recognized")
    fake_sdk.PropertyId = SimpleNamespace(SpeechServiceResponse_JsonResult="json")
    monkeypatch.setitem(sys.modules, "azure", types.ModuleType("azure"))
    monkeypatch.setitem(sys.modules, "azure.cognitiveservices", types.ModuleType("azure.cognitiveservices"))
    monkeypatch.setitem(sys.modules, "azure.cognitiveservices.speech", fake_sdk)
    monkeypatch.setattr(settings, "azure_speech_key", "not-a-real-key")
    monkeypatch.setattr(settings, "azure_speech_timeout_seconds", 1.0)
    wav_path = tmp_path / "input.wav"
    wav_path.write_bytes(b"placeholder")

    result = assess_wav_file(str(wav_path))
    assert result["status"] == "available"
    assert result["azure_recognition_text"] == "Azure recognized different text"
    assert result["PronScore"] == 84.0
    assert result["assessed_word_count"] == 1
    assert result["assessed_phoneme_count"] == 2
    assert observed["pronunciation"] == {
        "reference_text": "",
        "grading_system": "hundred",
        "granularity": "phoneme",
        "enable_miscue": False,
    }
    assert observed["prosody"] and observed["applied"]


def test_section_replay_conflict_restart_and_separate_azure_text(api, monkeypatch):
    client, SessionFactory = api
    llm = FundamentalsLLM()
    transcribe_calls = {"count": 0}

    async def transcribe(_audio, _filename):
        transcribe_calls["count"] += 1
        return LONG_SPEECH

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", transcribe)
    monkeypatch.setattr(routes, "analyze_audio", lambda *_args, **_kwargs: SpeechMetrics(
        duration_seconds=125, word_count=230, words_per_minute=110.4, pace_verdict="good"
    ))
    monkeypatch.setattr(routes, "assess_audio", lambda *_args, **_kwargs: {
        "status": "available", "Accuracy": 80, "Fluency": 82, "Prosody": 84,
        "PronScore": 86, "azure_recognition_text": "different azure recognition",
        "assessed_word_count": 220, "assessed_phoneme_count": 900,
        "assessed_duration_seconds": 124, "difficult_words": [],
        "locale": "en-US", "provider": "azure_speech",
    })

    started = client.post("/api/fundamentals/start").json()
    session_id = started["session_id"]
    routes._active_engines[session_id].llm = llm

    def send(body=b"same-audio"):
        return client.post(
            "/api/fundamentals/message",
            data={"session_id": str(session_id), "client_section_id": "stable-section"},
            files={"audio": ("clip.webm", body, "audio/webm")},
        )

    first = send()
    assert first.status_code == 200
    assert first.json()["user_text"] == LONG_SPEECH
    assert first.json()["pronunciation"]["azure_recognition_text"] != first.json()["user_text"]
    replay = send()
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert transcribe_calls["count"] == 1
    assert send(b"different-audio").status_code == 409

    routes._active_engines.clear()
    restart_replay = send()
    assert restart_replay.status_code == 200 and restart_replay.json()["replayed"] is True
    assert transcribe_calls["count"] == 1

    with SessionFactory() as db:
        row = db.query(AadharSection).one()
        assert row.transcript == LONG_SPEECH
        assert row.pronunciation["azure_recognition_text"] == "different azure recognition"
        assert all("audio" not in column["name"] for column in inspect(db.get_bind()).get_columns("aadhar_sections"))

    # Restore only the LLM warm cache for the first scoring call.
    with SessionFactory() as warm_db:
        recovered = FundamentalsEngine.rehydrate(warm_db, session_id, llm=llm)
    routes._active_engines[session_id] = recovered
    finished = client.post(f"/api/fundamentals/{session_id}/finish")
    assert finished.status_code == 200, finished.text
    payload = finished.json()
    assert payload["category_scores"]["pronunciation"] == 86.0
    assert payload["overall_score"] == 74.0
    assert payload["pronunciation_assessment"]["accuracy_score"] == 80.0
    assert payload["pronunciation_assessment"]["prosody_score"] == 84.0
    assert payload["pronunciation_assessment"]["azure_recognition_text"] == "different azure recognition"
    assert payload["vocabulary_recommendations"]
    assert payload["communication_dimensions"]["structure"] == {
        "score": 73.0,
        "feedback": "The ideas followed a clear sequence.",
        "provenance": "inferred",
    }
    assert payload["payload_version"] == 2
    assert llm.calls == 1

    routes._active_engines.clear()
    repeated = client.post(f"/api/fundamentals/{session_id}/finish")
    assert repeated.status_code == 200
    assert repeated.json() == payload
    assert llm.calls == 1
    with SessionFactory() as db:
        assert db.query(StrictReport).filter_by(session_id=session_id).count() == 1
        assert db.query(SkillScore).filter_by(session_id=session_id).count() == 7
        report = db.query(StrictReport).filter_by(session_id=session_id).one()
        assert report.report_payload == payload


def test_retry_after_post_stt_failure_does_not_recall_sarvam(api, monkeypatch):
    client, _SessionFactory = api
    session_id = client.post("/api/fundamentals/start").json()["session_id"]
    calls = {"stt": 0, "analysis": 0}

    async def transcribe(*_args):
        calls["stt"] += 1
        return LONG_SPEECH

    def analyze(*_args, **_kwargs):
        calls["analysis"] += 1
        if calls["analysis"] == 1:
            raise RuntimeError("injected after STT")
        return SpeechMetrics(duration_seconds=125, word_count=230)

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", transcribe)
    monkeypatch.setattr(routes, "analyze_audio", analyze)
    monkeypatch.setattr(routes, "assess_audio", lambda *_args: unavailable_pronunciation())
    request = {
        "data": {"session_id": str(session_id), "client_section_id": "retry-section"},
        "files": {"audio": ("clip.webm", b"stable", "audio/webm")},
    }
    assert client.post("/api/fundamentals/message", **request).status_code == 500
    assert client.post("/api/fundamentals/message", **request).status_code == 200
    assert calls == {"stt": 1, "analysis": 2}


def test_atomic_finalization_retry_uses_checkpoint(db_session, monkeypatch):
    llm = FundamentalsLLM()
    engine = FundamentalsEngine(db_session, llm=llm)
    session_id = engine.start_session()["session_id"]
    engine.add_speech(LONG_SPEECH)
    from app.engines import fundamentals as engine_module
    real_finalize = engine_module.finalize_session
    failures = {"remaining": 1}

    def fail_once(*args, **kwargs):
        if failures["remaining"]:
            failures["remaining"] -= 1
            raise RuntimeError("injected atomic failure")
        return real_finalize(*args, **kwargs)

    monkeypatch.setattr(engine_module, "finalize_session", fail_once)
    with pytest.raises(RuntimeError, match="atomic"):
        engine.finish()
    assert db_session.query(StrictReport).filter_by(session_id=session_id).count() == 0
    assert db_session.query(SkillScore).filter_by(session_id=session_id).count() == 0
    assert db_session.query(Session).filter_by(id=session_id).one().status == "active"
    result = FundamentalsEngine.rehydrate(db_session, session_id, llm=llm).finish()
    assert result["payload_version"] == 2
    assert llm.calls == 1
    assert db_session.query(Session).filter_by(id=session_id).one().status == "completed"


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def test_sqlite_upgrade_adds_full_report_json_columns(tmp_path, monkeypatch):
    legacy = create_engine(f"sqlite:///{tmp_path / 'legacy-aadhar.db'}")
    with legacy.begin() as connection:
        connection.execute(text(
            "CREATE TABLE strict_reports (id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL, "
            "mode VARCHAR(30) NOT NULL)"
        ))
    monkeypatch.setattr(init_db, "engine", legacy)
    init_db._upgrade_sqlite_schema()
    init_db._upgrade_sqlite_schema()
    columns = {column["name"] for column in inspect(legacy).get_columns("strict_reports")}
    assert {"metrics", "pronunciation_assessment", "vocabulary_recommendations", "report_payload"}.issubset(columns)
    legacy.dispose()


def test_vocabulary_endpoint_is_validated_and_duplicate_safe(api):
    client, SessionFactory = api
    card = {
        "source_type": "transcript_replacement",
        "original_phrase": "good result",
        "suggested_term": "measurable outcome",
        "simple_meaning": "a result expressed with evidence",
        "relevance": "Useful in project explanations",
        "topic_example": "The change produced a measurable outcome.",
        "usage_warning": "Do not use without evidence.",
    }
    first = client.post("/api/fundamentals/vocabulary", json=card)
    second = client.post("/api/fundamentals/vocabulary", json={**card, "suggested_term": "Measurable Outcome"})
    assert first.status_code == second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    assert first.json()["saved"] is True
    assert first.json()["already_saved"] is False
    assert second.json()["saved"] is False
    assert second.json()["already_saved"] is True
    assert second.json()["example_usage"] == card["topic_example"]
    assert client.post("/api/fundamentals/vocabulary", json={**card, "suggested_term": "x" * 101}).status_code == 422
    with SessionFactory() as db:
        assert db.query(Vocabulary).count() == 1


def test_safe_structured_logging_ignores_secrets_and_payloads(caplog):
    caplog.set_level(logging.INFO, logger="app.fundamentals")
    log_fundamentals(
        "section_completed",
        session_id=7,
        client_section_id="section-1",
        status="accepted",
        api_key="super-secret",
        transcript=LONG_SPEECH,
        headers={"authorization": "Bearer hidden"},
        raw_sdk_payload={"secret": "raw"},
    )
    rendered = caplog.text
    assert "section_completed" not in rendered  # fields stay structured, not interpolated
    assert "super-secret" not in rendered
    assert LONG_SPEECH[:40] not in rendered
    assert "Bearer hidden" not in rendered


@pytest.mark.skipif(
    os.getenv("RUN_REAL_AZURE_PRONUNCIATION_TEST") != "1",
    reason="opt-in real Azure check; disabled to prevent network calls",
)
def test_real_azure_pronunciation_opt_in():
    """Send only an explicitly consented local fixture when manually enabled."""
    from app.azure_pronunciation import assess_audio

    fixture_value = os.getenv("AZURE_PRONUNCIATION_TEST_AUDIO", "").strip()
    if not settings.azure_speech_key:
        pytest.fail("AZURE_SPEECH_KEY is required for the opt-in Azure test")
    if not fixture_value:
        pytest.fail("AZURE_PRONUNCIATION_TEST_AUDIO must point to a consented audio file")
    fixture_path = Path(fixture_value).expanduser().resolve()
    if not fixture_path.is_file():
        pytest.fail("AZURE_PRONUNCIATION_TEST_AUDIO does not exist")
    result = assess_audio(fixture_path.read_bytes(), fixture_path.suffix.lstrip("."))
    assert result["status"] in {"available", "partial"}, result.get("reason")
    assert result["accuracy_score"] is not None
    assert result["fluency_score"] is not None
    assert result["azure_recognition_text"].strip()


def test_legacy_omitted_section_id_is_hash_stable(api, monkeypatch):
    client, _SessionFactory = api
    session_id = client.post("/api/fundamentals/start").json()["session_id"]
    calls = {"stt": 0, "azure": 0}

    async def transcribe(*_args):
        calls["stt"] += 1
        return LONG_SPEECH

    def azure(*_args):
        calls["azure"] += 1
        return unavailable_pronunciation("credentials_absent")

    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", transcribe)
    monkeypatch.setattr(routes, "analyze_audio", lambda *_args, **_kwargs: SpeechMetrics(word_count=230))
    monkeypatch.setattr(routes, "assess_audio", azure)
    request = {
        "data": {"session_id": str(session_id)},
        "files": {"audio": ("clip.webm", b"legacy-stable", "audio/webm")},
    }
    first = client.post("/api/fundamentals/message", **request)
    second = client.post("/api/fundamentals/message", **request)
    assert first.status_code == second.status_code == 200
    assert first.json()["client_section_id"].startswith("legacy-")
    assert second.json()["client_section_id"] == first.json()["client_section_id"]
    assert second.json()["replayed"] is True
    assert calls == {"stt": 1, "azure": 1}


def test_continuous_azure_phrases_use_duration_weighting():
    from app.azure_pronunciation import _parse_results

    result = _parse_results([
        {
            "Duration": 10_000_000,
            "NBest": [{
                "Display": "short",
                "PronunciationAssessment": {"FluencyScore": 10, "ProsodyScore": 20},
                "Words": [],
            }],
        },
        {
            "Duration": 90_000_000,
            "NBest": [{
                "Display": "long phrase",
                "PronunciationAssessment": {"FluencyScore": 90, "ProsodyScore": 80},
                "Words": [],
            }],
        },
    ], "en-US")
    assert result["Fluency"] == 82.0
    assert result["Prosody"] == 74.0
    assert result["assessed_duration_seconds"] == 10.0


def test_local_audio_probe_applies_decode_time_and_process_timeout(monkeypatch):
    observed = {}
    monkeypatch.setattr("app.speech_analysis._ffmpeg", lambda: "ffmpeg")

    def run(command, **kwargs):
        observed["command"] = command
        observed["timeout"] = kwargs.get("timeout")
        return SimpleNamespace(stderr=b"time=00:00:03.25 silence_duration: 1.5")

    monkeypatch.setattr("app.speech_analysis.subprocess.run", run)
    metrics = __import__("app.speech_analysis", fromlist=["analyze_audio"]).analyze_audio(
        b"compressed-audio",
        "a meaningful response",
        max_seconds=3,
        timeout_seconds=2,
    )
    assert observed["timeout"] == 2
    assert observed["command"][0:2] == ["ffmpeg", "-nostdin"]
    assert observed["command"][observed["command"].index("-t") + 1] == "3.25"
    assert metrics.duration_seconds == 0.0  # capped decode is not accepted as measured evidence


def test_vocabulary_repository_recovers_from_unique_insert_race(tmp_path, monkeypatch):
    from sqlalchemy.exc import IntegrityError
    from app.repositories import VocabularyRepository

    engine = create_engine(f"sqlite:///{tmp_path / 'vocabulary-race.db'}")
    Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(text(
            "CREATE UNIQUE INDEX uq_test_vocabulary_word_nocase ON vocabulary(lower(word))"
        ))
    SessionFactory = sessionmaker(bind=engine)
    with SessionFactory() as losing_db:
        real_commit = losing_db.commit
        invoked = {"value": False}

        def conflict_once():
            if not invoked["value"]:
                invoked["value"] = True
                with SessionFactory() as winner:
                    winner.add(Vocabulary(word="Precise term", context="winner"))
                    winner.commit()
                raise IntegrityError("insert vocabulary", {}, RuntimeError("unique"))
            return real_commit()

        monkeypatch.setattr(losing_db, "commit", conflict_once)
        stored = VocabularyRepository.add(
            losing_db,
            "precise term",
            context="updated",
            definition="specific wording",
            example_usage="Use a precise term.",
        )
        assert stored.word == "Precise term"
        assert stored.context == "updated"
        assert stored.example_usage == "Use a precise term."
    with SessionFactory() as db:
        assert db.query(Vocabulary).count() == 1
    engine.dispose()
