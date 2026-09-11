"""
Coach Intervention Agent.

The coach steps in ONLY when it matters — not for every mistake.
It creates a brief "pause" in the scenario, gives a targeted correction,
and hands back to the character so the conversation continues.

Design principles:
- Rare, high-value interventions (over-correcting kills immersion)
- Warm, encouraging tone
- Always give a concrete "try saying..." alternative
- Keep it short (2-3 sentences) so the flow resumes quickly
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.llm_client import LLMClient
from app.agents.evaluator import EvaluationResult


@dataclass
class InterventionDecision:
    """Whether and why the coach should intervene."""
    should_intervene: bool
    reason: str = ""
    priority: str = "low"  # low, medium, high


COACH_INTERVENTION_PROMPT = """You are a warm, encouraging English coach. You just paused a practice conversation to give ONE quick, targeted tip. Then the conversation will resume.

WHAT THE USER JUST SAID:
"{user_text}"

WHAT THE EVALUATOR NOTICED:
- Mistakes: {mistakes}
- Missed opportunities: {missed}
- Reason for pausing: {reason}

Give a SHORT coaching moment (2-3 sentences max):
1. Point out ONE thing gently (the most important one).
2. Give a concrete "Try saying: ..." alternative.
3. Encourage them to continue.

Tone: warm, brief, encouraging — like a supportive coach whispering a tip.
Do NOT list multiple corrections. Pick the single most impactful one.
Do NOT be preachy. Keep it natural and quick.

Return ONLY the coaching message text (no JSON, no labels)."""


class CoachInterventionAgent:
    """
    Decides when to intervene and generates coaching messages.
    """

    def __init__(self, llm: Optional[LLMClient] = None):
        self.llm = llm or LLMClient()

    def should_intervene(
        self,
        evaluation: EvaluationResult,
        turn_count: int,
        interventions_so_far: int,
        transcript: list[dict],
    ) -> InterventionDecision:
        """
        Decide whether the coach should step in this turn.

        Conservative by design — only intervene for high-value moments.
        """
        # The evaluator explicitly flagged it
        if evaluation.needs_intervention:
            return InterventionDecision(
                should_intervene=True,
                reason=evaluation.intervention_reason or "The evaluator flagged this turn.",
                priority="high",
            )

        # High-severity mistakes are worth a pause
        high_severity = [m for m in evaluation.mistakes if m.get("severity") == "high"]
        if high_severity:
            mistake = high_severity[0]
            return InterventionDecision(
                should_intervene=True,
                reason=f"High-impact mistake: {mistake.get('original', '')}",
                priority="high",
            )

        # Multiple medium mistakes in one turn
        medium = [m for m in evaluation.mistakes if m.get("severity") == "medium"]
        if len(medium) >= 2:
            return InterventionDecision(
                should_intervene=True,
                reason="Several mistakes stacked up in this turn.",
                priority="medium",
            )

        return InterventionDecision(should_intervene=False)

    def generate_intervention(
        self,
        evaluation: EvaluationResult,
        user_text: str,
        transcript: list[dict],
    ) -> str:
        """
        Generate a short, targeted coaching message.
        """
        mistakes_text = "; ".join(
            f"'{m.get('original', '')}' → '{m.get('correction', '')}' ({m.get('explanation', '')})"
            for m in evaluation.mistakes[:3]
        ) or "None specific"

        missed_text = "; ".join(evaluation.missed_opportunities[:2]) or "None"

        reason = evaluation.intervention_reason
        if not reason and evaluation.mistakes:
            reason = "A quick fixable mistake worth pointing out."

        prompt = COACH_INTERVENTION_PROMPT.format(
            user_text=user_text,
            mistakes=mistakes_text,
            missed=missed_text,
            reason=reason or "A good coaching moment.",
        )

        message = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are a warm, concise English coach. Return only the coaching message.",
            max_tokens=200,
            temperature=0.6,
        )

        return message.strip()
