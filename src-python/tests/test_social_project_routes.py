"""Route tests for social + project-defense (mocked STT + engine LLM)."""

import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import main
from app.routes import social as social_route
from app.routes import project_defense as pd_route
from app.database import Base, get_db
from app.dialogue_persistence import SQLDialoguePersistence, dialogue_persistence_factory


class SocialLLM:
    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        if "THE GENERATED ADVICE" in prompt or "safety validator" in (system_prompt or "").lower():
            return json.dumps({
                "safe": True, "severity": "NONE", "violations": [],
                "flagged_fields": [], "reason": "ok", "requires_regeneration": False,
            })
        if "THE USER'S SITUATION" in prompt:
            return json.dumps({
                "what_you_know": ["You talk often"], "what_you_cant_know_yet": ["If it's romantic"],
                "possible_interpretations": [{"text": "Could be friendly", "confidence": "LOW"}],
                "whats_going_well": ["Fun"],
                "conversation_quality": {"summary": "Comfortable.", "strengths": ["Warm"], "improvements": ["Share more"]},
                "connection_opportunities": ["Share a story"], "playfulness_opportunities": [],
                "emotional_depth": {"current_level": "CASUAL", "assessment": "Casual.", "suggestion": "Go slow."},
                "energy_balance": {"assessment": "Balanced.", "user_effort": "MODERATE", "other_person_effort": "MODERATE"},
                "reciprocity": {"level": "UNCLEAR", "note": "Mixed.", "confidence": "LOW"},
                "authenticity": {"assessment": "Natural.", "suggestion": "Be yourself."},
                "how_to_do": ["Ask about her day"],
                "things_to_say": [{"line": "Coffee?", "why": "Low pressure."}],
                "avoid": ["Over-texting"],
                "next_move": {"action": "Suggest a low-key coffee.", "one_thing_to_do": "Share first.",
                              "one_thing_to_avoid": "Over-texting.", "one_example": "Coffee after class?"},
                "encouragement": "You got this.",
            })
        return json.dumps({
            "category_scores": {"confidence": 60, "warmth": 65, "humor": 55,
                                "conversation_flow": 58, "active_listening": 62, "delivery": 60},
            "overall_score": 60, "green_flags": ["Warm"], "red_flags": ["Too many questions"],
            "top_actions": ["Share more", "Add humor", "Slow down"], "strengths": ["Friendly"],
            "confidence_note": "Relax.", "summary": "Likable.",
        })

    def chat(self, context, user_message, max_tokens=None, temperature=None):
        context.add_user_message(user_message)
        r = "Ha, nice. What about you?"
        context.add_assistant_message(r)
        return r


class PDLLM:
    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        if "Generate" in prompt and "questions" in prompt:
            return json.dumps({"questions": ["Why this design?", "How does it scale?"]})
        if "next line to say" in (system_prompt or "").lower():
            return "Be specific — what happens under load?"
        return json.dumps({
            "category_scores": {"understanding_depth": 55, "defense_of_decisions": 50,
                                "technical_credibility": 52, "clarity": 60, "handling_pressure": 48},
            "overall_score": 53, "poke_holes": ["No load test"],
            "top_actions": ["Justify choices", "Add metrics", "Prep scale Qs"],
            "strengths": ["Clear"], "confidence_note": "Back it up.", "summary": "Needs rigor.",
        })


@pytest.fixture()
def client(monkeypatch):
    from tests._evidence import LONG_SPEECH

    async def fake_transcribe(audio_bytes, filename):
        return LONG_SPEECH
    monkeypatch.setattr("app.audio_transcribe.transcribe_audio", fake_transcribe)

    orig_social = social_route.SocialEngine.__init__
    orig_pd = pd_route.ProjectDefenseEngine.__init__
    monkeypatch.setattr(social_route.SocialEngine, "__init__",
                        lambda self, db, llm=None: orig_social(self, db, llm=SocialLLM()))
    monkeypatch.setattr(pd_route.ProjectDefenseEngine, "__init__",
                        lambda self, db, llm=None: orig_pd(self, db, llm=PDLLM()))

    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(test_engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    def override_db():
        db = TestingSession()
        try:
            yield db
        finally:
            db.close()

    def override_dialogue_factory():
        db = TestingSession()
        try:
            yield lambda mode: SQLDialoguePersistence(db, mode)
        finally:
            db.close()

    main.app.dependency_overrides[get_db] = override_db
    main.app.dependency_overrides[dialogue_persistence_factory] = override_dialogue_factory
    test_client = TestClient(main.app)
    try:
        yield test_client
    finally:
        pd_route._active_engines.clear()
        main.app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=test_engine)
        test_engine.dispose()


def test_social_scenarios_and_advice(client):
    r = client.get("/api/social/scenarios")
    assert r.status_code == 200 and len(r.json()["scenarios"]) > 0

    r = client.post("/api/social/advice", json={"situation": "I like someone in class."})
    assert r.status_code == 200
    body = r.json()
    assert body["next_move"]["action"]
    assert body["reciprocity"]["level"] in ("HIGH", "UNCLEAR", "LOW")
    assert body["reciprocity"]["confidence"] in ("HIGH", "MEDIUM", "LOW")
    assert body["conversation_quality"]["summary"]
    assert body["emotional_depth"]["current_level"] in ("SUPERFICIAL", "CASUAL", "PERSONAL", "EMOTIONALLY_CONNECTED")
    assert body["possible_interpretations"][0]["confidence"] in ("HIGH", "MEDIUM", "LOW")
    assert body["things_to_say"][0]["line"]


def test_social_roleplay_flow(client):
    r = client.post("/api/social/roleplay/start", json={"scenario": "date", "difficulty": 3})
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]

    files = {"audio": ("r.webm", b"x" * 3000, "audio/webm")}
    for index in range(6):
        r = client.post(
            "/api/social/roleplay/message",
            files=files,
            data={"session_id": str(sid), "client_turn_id": f"turn-{index + 1}"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["response_text"]

    r = client.post(f"/api/social/roleplay/{sid}/end")
    assert r.status_code == 200, r.text
    assert r.json()["overall_score"] == 60
    assert r.json()["green_flags"]


def test_project_defense_flow(client):
    r = client.post("/api/project-defense/start", json={
        "project": {"title": "PayFlow", "problem": "Slow", "solution": "API",
                    "tech": "Python", "role": "Lead", "results": "40% faster", "notes": ""},
        "panel_type": "technical", "intensity": 4,
    })
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    token = r.json()["access_token"]
    headers = {"X-Session-Capability": f"{token}"}

    files = {"audio": ("r.webm", b"x" * 3000, "audio/webm")}
    r = client.post(
        "/api/project-defense/message",
        files=files,
        data={"session_id": str(sid), "client_turn_id": "presentation-1", "access_token": token},
    )
    assert r.status_code == 200, r.text

    r = client.post(f"/api/project-defense/{sid}/grill/start", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["question"]

    files = {"audio": ("r.webm", b"x" * 3000, "audio/webm")}
    grill_complete = False
    for index in range(11):
        r = client.post(
            f"/api/project-defense/{sid}/grill/answer",
            files=files,
            data={"client_turn_id": f"answer-{index + 1}", "access_token": token},
        )
        assert r.status_code == 200, r.text
        grill_complete = bool(r.json().get("grill_complete"))
        if grill_complete:
            break
    assert grill_complete is True

    r = client.post(f"/api/project-defense/{sid}/finish", headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["overall_score"] == 53
    assert r.json()["poke_holes"]
