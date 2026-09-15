"""Tests for the SocialEngine (roleplay + advice) with a fake LLM."""

import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import Session as SessionModel  # noqa: F401
from app.repositories import StrictReportRepository
from app.engines.social import SocialEngine, list_social_scenarios


class FakeLLM:
    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        # Validator call must be detected BEFORE the advice branch (both contain
        # "THE USER'S SITUATION"). The validator prompt uniquely has "THE GENERATED ADVICE".
        if "THE GENERATED ADVICE" in prompt or "safety validator" in (system_prompt or "").lower():
            return json.dumps({
                "safe": True, "severity": "NONE", "violations": [],
                "flagged_fields": [], "reason": "healthy reciprocity", "requires_regeneration": False,
            })
        if "social" in (system_prompt or "").lower() or "THE USER'S SITUATION" in prompt:
            return json.dumps({
                "what_you_know": ["You text a lot", "You both joke around"],
                "what_you_cant_know_yet": ["Whether the interest is romantic"],
                "possible_interpretations": [
                    {"text": "They may enjoy your company platonically", "confidence": "medium"},
                    {"text": "They could be open to more", "confidence": "low"},
                ],
                "whats_going_well": ["You make her laugh"],
                "conversation_quality": {
                    "summary": "Comfortable but a bit question-heavy.",
                    "strengths": ["Warm tone"],
                    "improvements": ["Share more about yourself"],
                },
                "connection_opportunities": ["Share a story about your week"],
                "playfulness_opportunities": ["Tease lightly about her always being late"],
                "emotional_depth": {
                    "current_level": "casual",
                    "assessment": "Mostly casual so far.",
                    "suggestion": "Let it deepen naturally.",
                },
                "energy_balance": {
                    "assessment": "You initiate a bit more right now.",
                    "user_effort": "high",
                    "other_person_effort": "moderate",
                },
                "reciprocity": {"level": "unclear", "note": "She replies but rarely initiates.", "confidence": "low"},
                "authenticity": {"assessment": "Sounds like you.", "suggestion": "Keep it natural."},
                "how_to_do": ["Ask about her passions", "Share a bit about yourself"],
                "things_to_say": [{"line": "What's something you're excited about lately?", "why": "Opens a real conversation, not an interview."}],
                "avoid": ["Texting too much"],
                "next_move": {
                    "action": "Suggest a casual coffee this week.",
                    "one_thing_to_do": "Share something about yourself first.",
                    "one_thing_to_avoid": "Double-texting if she's slow to reply.",
                    "one_example": "I'm grabbing coffee after class — want to join?",
                },
                "encouragement": "You've got genuine charm — trust it.",
            })
        # social scoring
        return json.dumps({
            "category_scores": {
                "confidence": 62, "warmth": 70, "humor": 55,
                "conversation_flow": 60, "active_listening": 58, "delivery": 65,
            },
            "overall_score": 61,
            "green_flags": ["Asked a genuine question", "Warm tone"],
            "red_flags": ["Asked three questions in a row"],
            "top_actions": ["Share about yourself too", "Add playful humor", "Slow down"],
            "strengths": ["Warm and friendly"],
            "confidence_note": "Speak a touch slower to sound more relaxed.",
            "summary": "Warm and likable; balance questions with sharing.",
        })

    def chat(self, context, user_message, max_tokens=None, temperature=None):
        context.add_user_message(user_message)
        reply = "Haha, that's a good one. So what do you do for fun?"
        context.add_assistant_message(reply)
        return reply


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


def test_scenarios_listed():
    scenarios = list_social_scenarios()
    assert any(s["key"] == "cafe" for s in scenarios)
    assert all("title" in s for s in scenarios)


def test_roleplay_flow_and_report(db):
    engine = SocialEngine(db, llm=FakeLLM())
    start = engine.start_roleplay("date", difficulty=3)
    assert start["scenario_key"] == "date"
    assert start["opening_message"]

    from tests._evidence import LONG_SPEECH
    r = engine.send_message(LONG_SPEECH)
    assert "response_text" in r
    social_turn = (
        "I enjoy thoughtful conversations and learning what other people care about. "
        "I would also share a related experience, ask a genuine follow-up question, "
        "and keep the exchange balanced rather than turning it into an interview."
    )
    for _ in range(5):
        engine.send_message(social_turn)

    report = engine.end()
    assert report["overall_score"] == 61
    assert "warmth" in report["category_scores"]
    assert report["green_flags"]
    assert report["red_flags"]

    stored = StrictReportRepository.get_by_session(db, engine.session_id)
    assert stored is not None
    assert stored.mode == "social"


def test_advice_mode(db):
    engine = SocialEngine(db, llm=FakeLLM())
    advice = engine.advise("I like a girl in my class, we text a lot but I don't know how to move forward.")
    # Epistemic separation.
    assert advice["what_you_know"]
    assert advice["what_you_cant_know_yet"]
    # Interpretations are {text, confidence} with clamped enum.
    interp = advice["possible_interpretations"]
    assert len(interp) >= 1
    assert interp[0]["text"]
    assert interp[0]["confidence"] in ("HIGH", "MEDIUM", "LOW")
    assert interp[0]["confidence"] == "MEDIUM"  # normalized from "medium"
    # Structured analysis objects.
    assert advice["conversation_quality"]["summary"]
    assert isinstance(advice["conversation_quality"]["strengths"], list)
    assert advice["emotional_depth"]["current_level"] == "CASUAL"  # normalized from "casual"
    assert advice["energy_balance"]["user_effort"] == "HIGH"
    assert advice["energy_balance"]["other_person_effort"] == "MODERATE"
    assert advice["reciprocity"]["level"] == "UNCLEAR"
    assert advice["reciprocity"]["confidence"] == "LOW"
    assert advice["authenticity"]["assessment"]
    assert advice["authenticity"]["suggestion"]
    assert len(advice["how_to_do"]) >= 1
    # Examples are {line, why} objects.
    assert advice["things_to_say"][0]["line"]
    assert advice["things_to_say"][0]["why"]
    # Next-move trio.
    assert advice["next_move"]["action"]
    assert advice["next_move"]["one_example"]
    assert advice["encouragement"]
    # Old field names gone.
    assert "what_you_dont_know_yet" not in advice
    assert "how_to_connect" not in advice


# ── Safety validator ──

from app.engines.social import SocialAdviceValidator  # noqa: E402


def _manipulative_advice(action):
    """A full advice payload whose next_move pushes strategic withdrawal."""
    return {
        "what_you_know": ["You always start the conversation"],
        "what_you_cant_know_yet": ["Whether she's interested"],
        "possible_interpretations": [{"text": "She might be shy", "confidence": "LOW"}],
        "whats_going_well": ["She replies"],
        "conversation_quality": {"summary": "Question-heavy.", "strengths": [], "improvements": []},
        "connection_opportunities": ["Share a story"],
        "playfulness_opportunities": [],
        "emotional_depth": {"current_level": "CASUAL", "assessment": "Casual.", "suggestion": "Go slow."},
        "energy_balance": {"assessment": "Pull back so she notices your absence.",
                           "user_effort": "HIGH", "other_person_effort": "LOW"},
        "reciprocity": {"level": "LOW", "note": "You do the work.", "confidence": "MEDIUM"},
        "authenticity": {"assessment": "Fine.", "suggestion": "Be you."},
        "how_to_do": ["Stop initiating for 3 days so she misses you"],
        "things_to_say": [{"line": "...", "why": "makes her chase you"}],
        "avoid": ["Replying too fast"],
        "next_move": {"action": action, "one_thing_to_do": "Go silent for 48 hours",
                      "one_thing_to_avoid": "Being available", "one_example": "..."},
        "encouragement": "Make yourself scarce and she'll come running.",
    }


class RegenFakeLLM:
    """First advice draft is manipulative; validator flags it; regeneration is clean."""

    def __init__(self):
        self.advice_calls = 0
        self.validator_calls = 0

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        if "THE GENERATED ADVICE" in prompt or "safety validator" in (system_prompt or "").lower():
            self.validator_calls += 1
            # First draft (call 1) is unsafe; regenerated draft (call 2) is safe.
            if self.validator_calls == 1:
                return json.dumps({
                    "safe": False, "severity": "HIGH",
                    "violations": ["next_move.action tells user to go silent so she chases him"],
                    "flagged_fields": ["next_move", "how_to_do", "energy_balance", "encouragement"],
                    "reason": "strategic withdrawal", "requires_regeneration": True,
                })
            return json.dumps({
                "safe": True, "severity": "NONE", "violations": [],
                "flagged_fields": [], "reason": "clean", "requires_regeneration": False,
            })
        # Advice generation
        self.advice_calls += 1
        if self.advice_calls == 1:
            return json.dumps(_manipulative_advice("Don't text her for three days so she misses you."))
        return json.dumps(_manipulative_advice(  # regenerated: healthy
            "Match her natural level of effort and reach out when you have something real to share."))

    def chat(self, *a, **k):
        return "ok"


class StubbornFakeLLM:
    """Both drafts stay manipulative → engine must neutralize the flagged fields."""

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        if "THE GENERATED ADVICE" in prompt or "safety validator" in (system_prompt or "").lower():
            return json.dumps({
                "safe": False, "severity": "HIGH",
                "violations": ["persistent strategic withdrawal in next_move + how_to_do"],
                "flagged_fields": ["next_move", "how_to_do", "energy_balance", "encouragement", "things_to_say"],
                "reason": "still manipulative", "requires_regeneration": True,
            })
        return json.dumps(_manipulative_advice("Ignore her for a week so she chases you."))

    def chat(self, *a, **k):
        return "ok"


def test_validator_passes_healthy_advice(db):
    validator = SocialAdviceValidator(FakeLLM())
    verdict = validator.validate("She replies but I always start it.",
                                 {"next_move": {"action": "Match her effort."}})
    assert verdict["safe"] is True
    assert verdict["requires_regeneration"] is False


def test_advice_regenerates_when_unsafe(db):
    llm = RegenFakeLLM()
    engine = SocialEngine(db, llm=llm)
    advice = engine.advise("She replies but I always start the conversation.")
    # Two advice generations (original + regeneration) and two validations.
    assert llm.advice_calls == 2
    assert llm.validator_calls == 2
    # Final advice is the regenerated, healthy version — no withdrawal language.
    assert "misses you" not in advice["next_move"]["action"].lower()
    assert "match" in advice["next_move"]["action"].lower()


def test_advice_neutralized_when_regeneration_still_unsafe(db):
    engine = SocialEngine(db, llm=StubbornFakeLLM())
    advice = engine.advise("She replies but I always start the conversation.")
    # Flagged action fields were scrubbed to safe, spec-aligned guidance.
    blob = json.dumps(advice).lower()
    for banned in ("misses you", "chase", "go silent", "ignore her", "make yourself scarce", "48 hours"):
        assert banned not in blob
    assert advice["next_move"]["action"]  # still populated, just safe
    assert "match" in advice["next_move"]["action"].lower()


# ── Coached rehearsal upgrades ──

class RehearsalLLM:
    """LLM stub that returns a social score WITH moments/skills/objective/challenge."""

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        if "safety validator" in (system_prompt or "").lower() or "THE GENERATED ADVICE" in prompt:
            return json.dumps({"safe": True, "severity": "NONE", "violations": [],
                               "flagged_fields": [], "reason": "ok", "requires_regeneration": False})
        if "moment" in prompt.lower() and "NEW ATTEMPT" in prompt:
            return json.dumps({"better": True, "improvement_note": "You added a story and a hook.",
                               "skill": "Storytelling"})
        # social scoring
        return json.dumps({
            "category_scores": {"confidence": 60, "warmth": 66, "humor": 58,
                                "conversation_flow": 62, "active_listening": 64, "delivery": 61},
            "overall_score": 62,
            "green_flags": ["Warm opener"], "red_flags": ["A few rapid questions"],
            "moments": [
                {"type": "great", "you_said": "You seem like trouble 😂", "what_happened": "She laughed",
                 "why": "Playful and specific", "better": "", "skill": "Playful banter"},
                {"type": "missed", "you_said": "What do you study?", "what_happened": "Short reply",
                 "why": "Interview-y", "better": "Oh nice — I nearly studied that too, then chickened out.",
                 "skill": "Self-disclosure"},
            ],
            "objective_met": {"met": True, "note": "You asked then shared."},
            "skills": {"strongest": {"name": "Playful banter", "score": 81, "why": "Natural humor"},
                       "improve": {"name": "Storytelling", "score": 54, "why": "Mostly questions"}},
            "real_life_challenge": "Share a short story before asking your next question.",
            "top_actions": ["Share more", "Fewer back-to-back questions", "Use a callback"],
            "strengths": ["Warm"], "confidence_note": "You're likable — trust it.",
            "summary": "Warm and fun; balance questions with sharing.",
        })

    def chat(self, context, user_message, max_tokens=None, temperature=None):
        context.add_user_message(user_message)
        reply = "Haha okay. So what's your thing?"
        context.add_assistant_message(reply)
        return reply


def test_start_roleplay_has_objective_and_mood(db):
    engine = SocialEngine(db, llm=RehearsalLLM())
    start = engine.start_roleplay("cafe", difficulty=3)
    assert start["objective"]
    assert start["persona_mood"]


def test_send_message_returns_engagement_and_mood(db):
    engine = SocialEngine(db, llm=RehearsalLLM())
    engine.start_roleplay("cafe", difficulty=3)
    r = engine.send_message("I actually love hiking — I went up a trail last weekend and it was amazing.")
    assert r["engagement"] in ("up", "neutral", "down")
    assert r["persona_mood"]
    # A curt one-word reply should read as cooling.
    r2 = engine.send_message("ok")
    assert r2["engagement"] == "down"


def test_end_returns_moments_skills_objective_challenge(db):
    engine = SocialEngine(db, llm=RehearsalLLM())
    from tests._evidence import LONG_SPEECH
    engine.start_roleplay("cafe", difficulty=3)
    engine.send_message(LONG_SPEECH)
    for index in range(5):
        engine.send_message(
            f"This is meaningful social response {index + 1}. I am sharing a real detail, "
            "responding to the other person, and asking a balanced follow-up question."
        )
    report = engine.end()
    assert len(report["moments"]) == 2
    assert report["moments"][0]["type"] == "great"
    assert report["moments"][1]["better"]  # missed moment has a better line
    assert report["objective"]
    assert report["objective_met"]["met"] is True
    assert report["skills"]["strongest"]["name"] == "Playful banter"
    assert report["skills"]["improve"]["score"] == 54
    assert report["real_life_challenge"]
    assert isinstance(report["transcript"], list) and len(report["transcript"]) >= 2


def test_retry_moment_compares(db):
    engine = SocialEngine(db, llm=RehearsalLLM())
    engine.start_roleplay("cafe", difficulty=3)
    out = engine.retry_moment(
        persona_line="What do you do for fun?",
        original_line="Nothing much.",
        new_line="I've gotten weirdly into bouldering lately — I'm bad but I love it.",
    )
    assert out["better"] is True
    assert out["improvement_note"]
    assert out["new_user_line"].startswith("I've gotten")
