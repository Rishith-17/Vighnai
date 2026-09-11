"""
Confidence Practice Engine (Mode C).

Provides speaking challenges, analyzes confidence indicators,
and gives focused feedback on delivery rather than grammar.
"""

import random
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session as DBSession

from app.llm_client import LLMClient, ConversationContext
from app.repositories import ProfileRepository, SessionRepository


CONFIDENCE_ANALYSIS_PROMPT = """You are a speaking confidence coach. Analyze the user's spoken response for CONFIDENCE indicators only.

THE CHALLENGE WAS: "{challenge}"
USER'S RESPONSE: "{user_text}"

Analyze for:
1. Filler words (um, uh, like, basically, actually, you know, so, I mean)
2. Hedging/weak language (I think maybe, probably, kind of, sort of, I guess)
3. Self-corrections / sentence restarts
4. Clarity and structure of their response
5. Directness and assertiveness

Return JSON:
{{
    "filler_words_found": ["list of filler words used"],
    "filler_count": 0,
    "weak_phrases": [{{"original": "weak phrase", "stronger": "stronger alternative"}}],
    "confidence_score": 7.0,
    "delivery_notes": ["1-2 observations about their delivery"],
    "one_improvement": "The single most important thing to improve",
    "encouragement": "One sentence of specific, honest encouragement"
}}

Be direct. Focus on the 1 most impactful improvement. Return ONLY valid JSON."""


# Speaking challenges organized by difficulty
CHALLENGES = {
    1: [
        {"type": "introduce", "prompt": "Introduce yourself in 3-4 sentences.", "time_hint": "30 seconds"},
        {"type": "opinion", "prompt": "What's your favorite technology and why?", "time_hint": "30 seconds"},
        {"type": "describe", "prompt": "Describe what you did yesterday.", "time_hint": "30 seconds"},
    ],
    2: [
        {"type": "opinion", "prompt": "Do you think remote work is better than office work? Explain your view.", "time_hint": "1 minute"},
        {"type": "explain", "prompt": "Explain what you do for work to someone who knows nothing about tech.", "time_hint": "1 minute"},
        {"type": "story", "prompt": "Tell me about a time you learned something new.", "time_hint": "1 minute"},
    ],
    3: [
        {"type": "explain", "prompt": "Explain your most interesting project in 2 minutes.", "time_hint": "2 minutes"},
        {"type": "opinion", "prompt": "What do you think about AI replacing human jobs? Give a structured argument.", "time_hint": "2 minutes"},
        {"type": "persuade", "prompt": "Convince me to learn programming. Be compelling.", "time_hint": "1 minute"},
        {"type": "story", "prompt": "Tell a story about a challenge you overcame. Make it engaging.", "time_hint": "2 minutes"},
    ],
    4: [
        {"type": "present", "prompt": "Give a 2-minute presentation on a topic you're passionate about.", "time_hint": "2 minutes"},
        {"type": "debate", "prompt": "Argue both sides of this: 'Social media does more harm than good.'", "time_hint": "2 minutes"},
        {"type": "explain", "prompt": "Explain a complex technical concept to a 10-year-old.", "time_hint": "1 minute"},
        {"type": "impromptu", "prompt": "You have 5 seconds to think, then speak for 1 minute about: 'The future of education.'", "time_hint": "1 minute"},
    ],
    5: [
        {"type": "present", "prompt": "Give a 3-minute keynote speech on 'Why curiosity matters more than talent.'", "time_hint": "3 minutes"},
        {"type": "audience_q", "prompt": "You just gave a presentation. Answer this audience question: 'How do you handle failure when your approach doesn't work?'", "time_hint": "1 minute"},
        {"type": "impromptu", "prompt": "No preparation. Speak for 2 minutes about: 'Something most people get wrong.'", "time_hint": "2 minutes"},
        {"type": "pressure", "prompt": "Explain why you're the best candidate for your dream job. You have 60 seconds. Go.", "time_hint": "1 minute"},
    ],
}


class ConfidenceEngine:
    """
    Manages confidence/speaking practice sessions.
    Provides challenges, analyzes responses, and tracks improvement across attempts.
    """

    def __init__(self, db: DBSession, llm: Optional[LLMClient] = None):
        self.db = db
        self.llm = llm or LLMClient()
        self._session_id: Optional[int] = None
        self._transcript: list[dict] = []
        self._current_challenge: Optional[dict] = None
        self._attempts: list[dict] = []
        self._difficulty: int = 3

    def start_session(self, difficulty: int = 3) -> dict:
        """Start a confidence practice session."""
        self._difficulty = difficulty

        session = SessionRepository.create(
            self.db,
            session_type="confidence",
            topic="Speaking confidence practice",
            difficulty_level=difficulty,
        )
        self._session_id = session.id

        # Pick first challenge
        challenge = self._pick_challenge(difficulty)
        self._current_challenge = challenge

        return {
            "session_id": self._session_id,
            "challenge": challenge,
            "difficulty": difficulty,
        }

    def get_challenge(self, difficulty: Optional[int] = None) -> dict:
        """Get a new speaking challenge."""
        diff = difficulty or self._difficulty
        challenge = self._pick_challenge(diff)
        self._current_challenge = challenge
        self._attempts = []  # Reset attempts for new challenge
        return challenge

    def evaluate_attempt(self, user_text: str) -> dict:
        """
        Evaluate the user's speaking attempt for confidence indicators.

        Returns analysis with filler words, weak phrases, score, and one improvement.
        """
        if not self._current_challenge:
            raise RuntimeError("No active challenge. Call get_challenge() first.")

        challenge_prompt = self._current_challenge["prompt"]

        # Track the attempt
        attempt_num = len(self._attempts) + 1
        self._attempts.append({
            "attempt_number": attempt_num,
            "text": user_text,
            "timestamp": datetime.utcnow().isoformat(),
        })

        # Add to session transcript
        self._transcript.append({
            "role": "user",
            "text": user_text,
            "timestamp": datetime.utcnow().isoformat(),
            "challenge": challenge_prompt,
            "attempt": attempt_num,
        })

        # Analyze with LLM
        prompt = CONFIDENCE_ANALYSIS_PROMPT.format(
            challenge=challenge_prompt,
            user_text=user_text,
        )

        raw = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are a confidence analysis tool. Return only valid JSON.",
            max_tokens=512,
            temperature=0.3,
        )

        analysis = self._parse_analysis(raw)

        # Add improvement comparison if this is attempt 2+
        improved = False
        if attempt_num > 1:
            prev_score = self._attempts[-2].get("confidence_score", 5.0) if len(self._attempts) > 1 else 5.0
            current_score = analysis.get("confidence_score", 5.0)
            improved = current_score > prev_score

        # Store score in attempt record
        self._attempts[-1]["confidence_score"] = analysis.get("confidence_score", 5.0)

        result = {
            "attempt_number": attempt_num,
            "filler_words_found": analysis.get("filler_words_found", []),
            "filler_count": analysis.get("filler_count", 0),
            "weak_phrases": analysis.get("weak_phrases", []),
            "confidence_score": analysis.get("confidence_score", 5.0),
            "delivery_notes": analysis.get("delivery_notes", []),
            "one_improvement": analysis.get("one_improvement", ""),
            "encouragement": analysis.get("encouragement", ""),
            "improved": improved,
            "challenge": challenge_prompt,
        }

        self._transcript.append({
            "role": "assistant",
            "text": f"Score: {result['confidence_score']}/10. {result['one_improvement']}",
            "timestamp": datetime.utcnow().isoformat(),
        })

        return result

    def end_session(self) -> dict:
        """End the confidence session."""
        if self._session_id:
            SessionRepository.complete(self.db, self._session_id, self._transcript)

        return {
            "session_id": self._session_id,
            "transcript": self._transcript,
            "total_attempts": len(self._attempts),
        }

    def _pick_challenge(self, difficulty: int) -> dict:
        """Pick a random challenge at the given difficulty."""
        level = max(1, min(5, difficulty))
        options = CHALLENGES.get(level, CHALLENGES[3])
        return random.choice(options)

    def _parse_analysis(self, raw: str) -> dict:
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
        return {"confidence_score": 5.0, "one_improvement": "Keep practicing!", "filler_words_found": []}
