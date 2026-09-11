"""
Evaluator Agent.

Runs SILENTLY on every user message. It does not interrupt the conversation —
it observes, tracks patterns, and signals the orchestrator when something
worth acting on happens.

Responsibilities:
- Spot mistakes (grammar, word choice, phrasing)
- Track which hidden objectives are being met
- Notice missed opportunities (where a better phrasing was expected)
- Score confidence/delivery on each turn
- Flag when a coaching intervention would help
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Optional

from app.llm_client import LLMClient


@dataclass
class EvaluationResult:
    """The evaluator's silent assessment of a single user turn."""
    mistakes: list[dict] = field(default_factory=list)
    # each: {"original": str, "correction": str, "explanation": str, "severity": "low|medium|high"}
    objectives_met: list[str] = field(default_factory=list)
    missed_opportunities: list[str] = field(default_factory=list)
    filler_words: list[str] = field(default_factory=list)
    confidence_score: float = 5.0  # 0-10
    good_usage: list[str] = field(default_factory=list)
    needs_intervention: bool = False
    intervention_reason: str = ""


EVALUATOR_PROMPT = """You are a silent language evaluator observing a practice conversation. You do NOT talk to the user — you only assess their latest message.

HIDDEN OBJECTIVES (the user should practice these, but doesn't know it):
{objectives}

SCENARIO CONTEXT:
{scenario_context}

RECENT CONVERSATION (last few turns):
{recent_transcript}

USER'S LATEST MESSAGE:
"{user_text}"

Assess ONLY the user's latest message. Be precise and honest.

Return JSON:
{{
    "mistakes": [
        {{"original": "exact phrase from user", "correction": "better version", "explanation": "brief why", "severity": "low|medium|high"}}
    ],
    "objectives_met": ["which hidden objectives this message satisfied, exact strings from the list"],
    "missed_opportunities": ["places where a target pattern was expected but not used"],
    "filler_words": ["filler words used: um, uh, like, basically, actually, you know"],
    "confidence_score": 7.0,
    "good_usage": ["things the user did well"],
    "needs_intervention": false,
    "intervention_reason": "if needs_intervention is true, one sentence why coaching would help now"
}}

RULES:
- Only flag GENUINE mistakes, not style preferences.
- needs_intervention should be TRUE only for a repeated high-severity mistake OR a clear missed objective that keeps recurring — not for every small error.
- Match objectives_met strings EXACTLY to the objectives list.
- Return ONLY valid JSON."""


class EvaluatorAgent:
    """
    Silent evaluator that assesses each user turn without interrupting.
    """

    def __init__(self, llm: Optional[LLMClient] = None):
        self.llm = llm or LLMClient()

    def evaluate_turn(
        self,
        user_text: str,
        objectives: list[str],
        transcript: list[dict],
        scenario: Optional["Scenario"] = None,
    ) -> EvaluationResult:
        """
        Evaluate a single user turn silently.

        Returns an EvaluationResult that the orchestrator uses to decide
        whether to intervene, escalate, or continue.
        """
        if not user_text.strip():
            return EvaluationResult(confidence_score=0.0)

        objectives_text = "\n".join(f"- {o}" for o in objectives) if objectives else "None specified"

        scenario_context = ""
        if scenario:
            scenario_context = f"{scenario.setting}. {scenario.situation}"

        recent_transcript = self._format_recent(transcript, limit=6)

        prompt = EVALUATOR_PROMPT.format(
            objectives=objectives_text,
            scenario_context=scenario_context or "General conversation",
            recent_transcript=recent_transcript,
            user_text=user_text,
        )

        raw = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are a precise silent evaluation tool. Return only valid JSON.",
            max_tokens=768,
            temperature=0.2,
        )

        data = self._parse(raw)

        return EvaluationResult(
            mistakes=data.get("mistakes", []),
            objectives_met=data.get("objectives_met", []),
            missed_opportunities=data.get("missed_opportunities", []),
            filler_words=data.get("filler_words", []),
            confidence_score=float(data.get("confidence_score", 5.0)),
            good_usage=data.get("good_usage", []),
            needs_intervention=bool(data.get("needs_intervention", False)),
            intervention_reason=data.get("intervention_reason", ""),
        )

    def _format_recent(self, transcript: list[dict], limit: int = 6) -> str:
        """Format the most recent transcript entries."""
        if not transcript:
            return "(conversation just started)"
        recent = transcript[-limit:]
        lines = []
        for entry in recent:
            role = entry.get("role", "unknown")
            text = entry.get("text", "")
            if role == "user":
                label = "USER"
            elif role == "coach":
                label = "COACH"
            else:
                label = "CHARACTER"
            lines.append(f"{label}: {text}")
        return "\n".join(lines)

    def _parse(self, raw: str) -> dict:
        """Parse LLM JSON response."""
        text = raw.strip()
        if text.startswith("```json"):
            text = text[7:]
        if text.startswith("```"):
            text = text[3:]
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()

        try:
            return json.loads(text)
        except json.JSONDecodeError:
            start = text.find("{")
            end = text.rfind("}") + 1
            if start >= 0 and end > start:
                try:
                    return json.loads(text[start:end])
                except json.JSONDecodeError:
                    pass
        return {
            "mistakes": [],
            "objectives_met": [],
            "confidence_score": 5.0,
            "needs_intervention": False,
        }
