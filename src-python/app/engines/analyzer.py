"""
Session Analysis & Feedback Engine.

Analyzes a completed session transcript and produces structured feedback:
- Grammar mistakes with corrections
- Filler words detected
- Confidence observations
- Skill scores
- Top 1-3 priority improvements
"""

import json
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy.orm import Session as DBSession

from app.llm_client import LLMClient
from app.repositories import (
    SummaryRepository,
    SkillScoreRepository,
    MistakeRepository,
)


ANALYSIS_PROMPT = """You are an English coaching AI analyzing a practice session transcript.

Analyze ONLY the USER's messages (not the assistant's) and return a valid JSON object with these exact fields:

{{
    "important_mistakes": [
        {{"original": "exact text from user", "correction": "corrected version", "explanation": "brief explanation"}}
    ],
    "filler_words": ["list of filler words the user used, e.g. um, uh, like, basically, actually"],
    "repeated_mistakes": ["patterns that appeared more than once"],
    "confidence_observations": ["observations about speaking confidence"],
    "what_improved": ["things the user did well or improved on"],
    "what_needs_work": ["areas that need improvement"],
    "strongest_area": "one word/phrase for their best skill area",
    "biggest_weakness": "one word/phrase for their main weakness",
    "overall_score": 7.0,
    "skill_scores": {{
        "grammar": 7.0,
        "vocabulary": 7.0,
        "fluency": 7.0,
        "clarity": 7.0,
        "confidence": 7.0
    }},
    "recommended_next_practice": "one sentence describing what they should practice next"
}}

RULES:
- Scores are 0-10 (be honest, not generous).
- Focus on the 1-3 MOST IMPORTANT improvements, not every tiny error.
- "important_mistakes" should have max 5 entries, prioritized by impact.
- Only flag genuine mistakes, not stylistic preferences.
- Be specific with corrections — show the exact fix.
- Return ONLY valid JSON, no markdown, no explanation outside the JSON.

Session type: {session_type}
User English level: {english_level}

TRANSCRIPT:
{transcript_text}"""


@dataclass
class SessionFeedback:
    """Structured feedback from session analysis."""

    session_id: int
    important_mistakes: list[dict] = field(default_factory=list)
    filler_words: list[str] = field(default_factory=list)
    repeated_mistakes: list[str] = field(default_factory=list)
    confidence_observations: list[str] = field(default_factory=list)
    what_improved: list[str] = field(default_factory=list)
    what_needs_work: list[str] = field(default_factory=list)
    strongest_area: str = ""
    biggest_weakness: str = ""
    overall_score: float = 0.0
    skill_scores: dict[str, float] = field(default_factory=dict)
    recommended_next_practice: str = ""


class SessionAnalyzer:
    """
    Analyzes session transcripts and produces structured feedback.
    Stores results in the database and updates skill scores.
    """

    def __init__(self, db: Optional[DBSession], llm: Optional[LLMClient] = None):
        # `db` is None in owner-scoped mode: the caller owns persistence and
        # passes persist=False so this engine performs pure analysis.
        self.db = db
        self.llm = llm or LLMClient()

    def analyze(
        self,
        session_id: int | str,
        transcript: list[dict],
        session_type: str = "conversation",
        english_level: str = "intermediate",
        persist: bool = True,
    ) -> SessionFeedback:
        """
        Analyze a session transcript and return structured feedback.

        Args:
            session_id: The session ID to associate feedback with
            transcript: List of {role, text} entries
            session_type: conversation, interview, or confidence
            english_level: User's current level

        Returns:
            SessionFeedback with all analysis results
        """
        # Build transcript text for the LLM
        transcript_text = self._format_transcript(transcript)

        if not transcript_text.strip():
            return SessionFeedback(session_id=session_id)

        # Ask LLM to analyze
        prompt = ANALYSIS_PROMPT.format(
            session_type=session_type,
            english_level=english_level,
            transcript_text=transcript_text,
        )

        raw_response = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are a precise English analysis tool. Return only valid JSON.",
            max_tokens=2048,
            temperature=0.3,
        )

        # Parse JSON response
        analysis = self._parse_analysis(raw_response)

        # Build feedback object
        feedback = SessionFeedback(
            session_id=session_id,
            important_mistakes=analysis.get("important_mistakes", []),
            filler_words=analysis.get("filler_words", []),
            repeated_mistakes=analysis.get("repeated_mistakes", []),
            confidence_observations=analysis.get("confidence_observations", []),
            what_improved=analysis.get("what_improved", []),
            what_needs_work=analysis.get("what_needs_work", []),
            strongest_area=analysis.get("strongest_area", ""),
            biggest_weakness=analysis.get("biggest_weakness", ""),
            overall_score=float(analysis.get("overall_score", 5.0)),
            skill_scores=analysis.get("skill_scores", {}),
            recommended_next_practice=analysis.get("recommended_next_practice", ""),
        )

        if persist:
            self._save_feedback(feedback, session_id)

        return feedback

    def _format_transcript(self, transcript: list[dict]) -> str:
        """Format transcript entries into readable text."""
        lines = []
        for entry in transcript:
            role = entry.get("role", "unknown")
            text = entry.get("text", "")
            label = "USER" if role == "user" else "COACH"
            lines.append(f"{label}: {text}")
        return "\n".join(lines)

    def _parse_analysis(self, raw_response: str) -> dict:
        """Parse LLM response into a dict, handling edge cases."""
        # Strip markdown code fences if present
        text = raw_response.strip()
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
            # Try to find JSON object in the response
            start = text.find("{")
            end = text.rfind("}") + 1
            if start >= 0 and end > start:
                try:
                    return json.loads(text[start:end])
                except json.JSONDecodeError:
                    pass
            # Return empty analysis if parsing fails
            return {}

    def _save_feedback(self, feedback: SessionFeedback, session_id: int):
        """Persist feedback to database."""
        # Save session summary
        SummaryRepository.create(
            self.db,
            session_id=session_id,
            important_mistakes=feedback.important_mistakes,
            repeated_mistakes=feedback.repeated_mistakes,
            confidence_observations=feedback.confidence_observations,
            what_improved=feedback.what_improved,
            what_needs_work=feedback.what_needs_work,
            recommended_next_practice=feedback.recommended_next_practice,
            overall_score=feedback.overall_score,
            strongest_area=feedback.strongest_area,
            biggest_weakness=feedback.biggest_weakness,
        )

        # Save skill scores
        for skill_name, score in feedback.skill_scores.items():
            SkillScoreRepository.record(
                self.db,
                skill_name=skill_name,
                category="english",
                score=score,
                session_id=session_id,
            )

        # Track mistakes for long-term memory
        for mistake in feedback.important_mistakes:
            MistakeRepository.add_or_increment(
                self.db,
                original_text=mistake.get("original", ""),
                correction=mistake.get("correction", ""),
                explanation=mistake.get("explanation", ""),
                category="grammar",
            )
