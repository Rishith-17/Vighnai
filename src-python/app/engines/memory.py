"""
Personal Memory & Profile Learning Engine.

After each session, extracts long-term-worthy information and updates the user profile.
Only saves useful observations — does NOT treat every message as permanent memory.

Decision logic:
- Recurring mistakes → increase priority
- Improvements detected → reduce priority of that weakness
- New interests/facts mentioned → save to profile
- Filler word patterns → track in profile
- Confidence patterns → track in coaching memory
"""

import json
from typing import Optional

from sqlalchemy.orm import Session as DBSession

from app.llm_client import LLMClient
from app.repositories import (
    ProfileRepository,
    MistakeRepository,
    CoachingMemoryRepository,
    SessionRepository,
    SummaryRepository,
    SkillScoreRepository,
)
from app.engines.analyzer import SessionFeedback


MEMORY_EXTRACTION_PROMPT = """You are a coaching memory system. Given the session feedback, decide what long-term information to save about this user.

SESSION FEEDBACK:
- Type: {session_type}
- Score: {overall_score}/10
- Mistakes: {mistakes}
- Filler words: {filler_words}
- Strengths: {what_improved}
- Weaknesses: {what_needs_work}
- Confidence observations: {confidence_observations}

CURRENT USER PROFILE:
- English level: {english_level}
- Known weaknesses: {current_weaknesses}
- Known filler words: {current_fillers}
- Interests: {current_interests}

RULES:
- Only save information useful for FUTURE coaching sessions.
- Don't save trivial or one-time observations.
- Focus on PATTERNS, not single instances.
- If a weakness keeps appearing, mark it as high priority.
- If something improved, note that it's getting better.

Return JSON:
{{
    "profile_updates": {{
        "current_english_level": null or "beginner/intermediate/advanced" (only if level clearly changed),
        "new_weaknesses": ["only genuinely new weaknesses not already tracked"],
        "resolved_weaknesses": ["weaknesses that seem fixed now"],
        "new_filler_words": ["filler words not already in profile"],
        "new_interests": ["interests mentioned that aren't already tracked"]
    }},
    "coaching_observations": [
        {{"key": "short_key", "value": "observation", "category": "observation|preference|habit"}}
    ],
    "should_increase_difficulty": true or false,
    "should_decrease_difficulty": true or false,
    "reasoning": "one sentence explaining your decisions"
}}

Return ONLY valid JSON."""


class MemoryManager:
    """
    Manages long-term learning about the user.
    Updates profile, coaching memory, and resolves improvements.
    """

    def __init__(self, db: DBSession, llm: Optional[LLMClient] = None):
        self.db = db
        self.llm = llm or LLMClient()

    def process_session_feedback(self, feedback: SessionFeedback, session_type: str = "conversation") -> dict:
        """
        Process session feedback and update long-term memory.

        Args:
            feedback: Structured feedback from SessionAnalyzer
            session_type: Type of session (conversation/interview/confidence)

        Returns:
            dict summarizing what was updated
        """
        profile = ProfileRepository.ensure_exists(self.db)

        # Ask LLM what to remember
        extraction = self._extract_memories(feedback, profile, session_type)

        # Apply updates
        updates_made = []

        # 1. Profile updates
        profile_updates = extraction.get("profile_updates", {})
        self._apply_profile_updates(profile_updates, updates_made)

        # 2. Coaching observations
        observations = extraction.get("coaching_observations", [])
        for obs in observations:
            if obs.get("key") and obs.get("value"):
                CoachingMemoryRepository.set(
                    self.db,
                    key=obs["key"],
                    value=obs["value"],
                    category=obs.get("category", "observation"),
                )
                updates_made.append(f"Memory: {obs['key']}")

        # 3. Resolve improved mistakes
        resolved = profile_updates.get("resolved_weaknesses", [])
        self._resolve_improved_mistakes(resolved, updates_made)

        return {
            "updates_made": updates_made,
            "should_increase_difficulty": extraction.get("should_increase_difficulty", False),
            "should_decrease_difficulty": extraction.get("should_decrease_difficulty", False),
            "reasoning": extraction.get("reasoning", ""),
        }

    def update_from_recurring_mistakes(self) -> list[str]:
        """
        Check for recurring mistakes and update the profile to reflect them.
        Called periodically or after multiple sessions.
        """
        updates = []
        recurring = MistakeRepository.get_recurring(self.db, min_frequency=3, limit=5)

        if recurring:
            profile = ProfileRepository.get(self.db)
            if profile:
                # Add recurring mistakes to profile weaknesses
                current_weaknesses = profile.weaknesses or []
                new_weaknesses = []
                for mistake in recurring:
                    summary = f"{mistake.category}: {mistake.original_text[:50]}"
                    if summary not in current_weaknesses:
                        new_weaknesses.append(summary)

                if new_weaknesses:
                    all_weaknesses = current_weaknesses + new_weaknesses
                    ProfileRepository.update(self.db, weaknesses=all_weaknesses[-10:])  # Keep last 10
                    updates.append(f"Added {len(new_weaknesses)} recurring weaknesses to profile")

        return updates

    def get_learning_summary(self) -> dict:
        """Get a summary of what the system has learned about the user."""
        profile = ProfileRepository.get(self.db)
        memories = CoachingMemoryRepository.get_all(self.db)
        recurring_mistakes = MistakeRepository.get_recurring(self.db, min_frequency=2, limit=5)
        latest_scores = SkillScoreRepository.get_all_latest(self.db)

        return {
            "profile": {
                "name": profile.name if profile else "",
                "level": profile.current_english_level if profile else "intermediate",
                "weaknesses": profile.weaknesses if profile else [],
                "strengths": profile.strengths if profile else [],
                "filler_words": profile.frequent_filler_words if profile else [],
            },
            "observations": [{"key": m.key, "value": m.value} for m in memories[:10]],
            "recurring_mistakes": [
                {"text": m.original_text, "correction": m.correction, "frequency": m.frequency}
                for m in recurring_mistakes
            ],
            "skill_scores": {s.skill_name: s.score for s in latest_scores},
        }

    def _extract_memories(self, feedback: SessionFeedback, profile, session_type: str) -> dict:
        """Use LLM to decide what to save from session feedback."""
        prompt = MEMORY_EXTRACTION_PROMPT.format(
            session_type=session_type,
            overall_score=feedback.overall_score,
            mistakes=json.dumps(feedback.important_mistakes[:3]),
            filler_words=json.dumps(feedback.filler_words),
            what_improved=json.dumps(feedback.what_improved),
            what_needs_work=json.dumps(feedback.what_needs_work),
            confidence_observations=json.dumps(feedback.confidence_observations),
            english_level=profile.current_english_level,
            current_weaknesses=json.dumps(profile.weaknesses or []),
            current_fillers=json.dumps(profile.frequent_filler_words or []),
            current_interests=json.dumps(profile.interests or []),
        )

        raw = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are a memory extraction tool. Return only valid JSON.",
            max_tokens=512,
            temperature=0.2,
        )

        return self._parse_json(raw)

    def _apply_profile_updates(self, updates: dict, updates_made: list):
        """Apply profile updates from extracted memories."""
        profile = ProfileRepository.get(self.db)
        if not profile:
            return

        changes = {}

        # English level change
        new_level = updates.get("current_english_level")
        if new_level and new_level in ("beginner", "intermediate", "advanced"):
            if new_level != profile.current_english_level:
                changes["current_english_level"] = new_level
                updates_made.append(f"Level updated: {new_level}")

        # New weaknesses
        new_weaknesses = updates.get("new_weaknesses", [])
        if new_weaknesses:
            current = profile.weaknesses or []
            merged = list(set(current + new_weaknesses))[-10:]
            changes["weaknesses"] = merged
            updates_made.append(f"Added {len(new_weaknesses)} weaknesses")

        # New filler words
        new_fillers = updates.get("new_filler_words", [])
        if new_fillers:
            current = profile.frequent_filler_words or []
            merged = list(set(current + new_fillers))
            changes["frequent_filler_words"] = merged
            updates_made.append(f"Tracked filler words: {new_fillers}")

        # New interests
        new_interests = updates.get("new_interests", [])
        if new_interests:
            current = profile.interests or []
            merged = list(set(current + new_interests))[-15:]
            changes["interests"] = merged
            updates_made.append(f"Added interests: {new_interests}")

        if changes:
            ProfileRepository.update(self.db, **changes)

    def _resolve_improved_mistakes(self, resolved_descriptions: list, updates_made: list):
        """Mark mistakes as resolved if the user has improved."""
        if not resolved_descriptions:
            return

        unresolved = MistakeRepository.get_unresolved(self.db, limit=50)
        for mistake in unresolved:
            for desc in resolved_descriptions:
                if desc.lower() in mistake.original_text.lower() or desc.lower() in mistake.category.lower():
                    MistakeRepository.resolve(self.db, mistake.id)
                    updates_made.append(f"Resolved: {mistake.original_text[:30]}")
                    break

    def _parse_json(self, raw: str) -> dict:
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
        return {"profile_updates": {}, "coaching_observations": []}
