"""
Try Again Engine.

Manages the speak-again loop:
1. Show user their mistake and the correction
2. Play the correct version via TTS
3. User speaks their improved attempt
4. Compare original → correction → new attempt
5. Determine if improved
"""

from dataclasses import dataclass
from typing import Optional

from app.llm_client import LLMClient


COMPARISON_PROMPT = """You are evaluating whether a user's second attempt at a sentence improved compared to their first attempt.

ORIGINAL MISTAKE: "{original}"
TARGET CORRECTION: "{correction}"
USER'S NEW ATTEMPT: "{new_attempt}"

Evaluate:
1. Did the user fix the specific error?
2. Is the new attempt closer to the correction?
3. Are there any new issues?

Return a JSON object:
{{
    "improved": true or false,
    "score_before": 1-10,
    "score_after": 1-10,
    "feedback": "one sentence of feedback",
    "remaining_issues": ["list of remaining issues, empty if none"]
}}

Be encouraging but honest. Return ONLY valid JSON."""


@dataclass
class TryAgainAttempt:
    """A single try-again attempt record."""

    original_text: str
    correction: str
    explanation: str
    new_attempt: str = ""
    improved: bool = False
    score_before: float = 0.0
    score_after: float = 0.0
    feedback: str = ""
    remaining_issues: list[str] = None

    def __post_init__(self):
        if self.remaining_issues is None:
            self.remaining_issues = []


class TryAgainEngine:
    """
    Manages the try-again correction loop.

    Flow:
    1. get_correction() — returns the correction + explanation for display/TTS
    2. evaluate_attempt() — compares user's new spoken attempt with the target
    """

    def __init__(self, llm: Optional[LLMClient] = None):
        self.llm = llm or LLMClient()

    def get_correction(self, mistake: dict) -> dict:
        """
        Prepare a correction for the try-again flow.

        Args:
            mistake: dict with 'original', 'correction', 'explanation'

        Returns:
            dict with all info needed for the UI and TTS
        """
        return {
            "original": mistake.get("original", ""),
            "correction": mistake.get("correction", ""),
            "explanation": mistake.get("explanation", ""),
            "tts_text": mistake.get("correction", ""),  # Text to send to TTS
            "instruction": f"Try saying: \"{mistake.get('correction', '')}\"",
        }

    def evaluate_attempt(
        self,
        original: str,
        correction: str,
        new_attempt: str,
    ) -> TryAgainAttempt:
        """
        Evaluate the user's new attempt against the correction.

        Args:
            original: The original mistaken text
            correction: The target correct version
            new_attempt: What the user said in their retry

        Returns:
            TryAgainAttempt with comparison results
        """
        # Quick check: if new attempt is very close to correction, it's improved
        if self._is_close_match(new_attempt, correction):
            return TryAgainAttempt(
                original_text=original,
                correction=correction,
                explanation="",
                new_attempt=new_attempt,
                improved=True,
                score_before=4.0,
                score_after=9.0,
                feedback="Excellent! You got it right.",
                remaining_issues=[],
            )

        # Use LLM for nuanced comparison
        prompt = COMPARISON_PROMPT.format(
            original=original,
            correction=correction,
            new_attempt=new_attempt,
        )

        raw_response = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are a precise evaluation tool. Return only valid JSON.",
            max_tokens=256,
            temperature=0.2,
        )

        result = self._parse_result(raw_response)

        return TryAgainAttempt(
            original_text=original,
            correction=correction,
            explanation="",
            new_attempt=new_attempt,
            improved=result.get("improved", False),
            score_before=float(result.get("score_before", 4.0)),
            score_after=float(result.get("score_after", 5.0)),
            feedback=result.get("feedback", "Keep practicing!"),
            remaining_issues=result.get("remaining_issues", []),
        )

    def _is_close_match(self, attempt: str, target: str) -> bool:
        """Check if the attempt is essentially the same as the target."""
        # Normalize both strings for comparison
        a = attempt.lower().strip().rstrip(".").rstrip(",").strip()
        t = target.lower().strip().rstrip(".").rstrip(",").strip()
        # Direct match
        if a == t:
            return True
        # Allow very minor differences (typo-level) for longer strings
        if len(a) > 10 and len(t) > 10 and abs(len(a) - len(t)) <= 3:
            # Check word-level similarity
            a_words = a.split()
            t_words = t.split()
            if len(a_words) == len(t_words):
                diffs = sum(1 for x, y in zip(a_words, t_words) if x != y)
                # Allow at most 1 word difference in long sentences, 0 in short
                if len(a_words) >= 6 and diffs <= 1:
                    return True
            # Also allow extra words appended (user added more context)
            if len(a_words) > len(t_words) and a_words[:len(t_words)] == t_words:
                return True
        return False

    def _parse_result(self, raw: str) -> dict:
        """Parse LLM JSON response."""
        import json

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
        return {"improved": False, "feedback": "Could not evaluate. Try again."}
