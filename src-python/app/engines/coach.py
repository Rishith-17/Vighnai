"""
Coach Brain — the intelligent recommendation engine.

Inspects user profile, recent sessions, skill scores, and recurring mistakes
to decide the most useful exercise for the user right now.

This powers both the "Coach Me" button and the daily practice plan.
"""

from datetime import datetime, timedelta
from typing import Optional
from dataclasses import dataclass

from sqlalchemy.orm import Session as DBSession

from app.repositories import (
    ProfileRepository,
    SessionRepository,
    SummaryRepository,
    SkillScoreRepository,
    MistakeRepository,
    CoachingMemoryRepository,
)


@dataclass
class CoachRecommendation:
    """A coaching recommendation for the user."""

    mode: str  # conversation, interview, confidence
    topic: str
    reason: str
    difficulty: int  # 1-5
    duration_minutes: int
    exercise_description: str


class CoachBrain:
    """
    Decides what the user should practice next based on their history.

    Priority logic:
    1. Recurring unresolved weaknesses → target those
    2. Skill scores that are declining or lowest → focus there
    3. Mode variety → don't do the same mode repeatedly
    4. User goals → weight toward goal-relevant exercises
    5. Difficulty based on recent performance
    """

    def __init__(self, db: DBSession):
        self.db = db

    def recommend(self) -> CoachRecommendation:
        """
        Generate the best exercise recommendation for right now.
        This powers the "Coach Me" button.
        """
        profile = ProfileRepository.ensure_exists(self.db)
        recent_sessions = SessionRepository.get_recent(self.db, limit=5)
        recurring_mistakes = MistakeRepository.get_recurring(self.db, min_frequency=2, limit=5)
        latest_scores = SkillScoreRepository.get_all_latest(self.db)
        recent_summaries = SummaryRepository.get_recent(self.db, limit=3)

        # Determine the best mode
        mode = self._pick_mode(recent_sessions)

        # Determine focus area and topic
        topic, reason = self._pick_focus(
            profile, recurring_mistakes, latest_scores, recent_summaries, mode
        )

        # Determine difficulty
        difficulty = self._pick_difficulty(latest_scores, recent_summaries)

        # Determine duration
        duration = profile.preferred_practice_duration or 10

        # Build exercise description
        description = self._build_description(mode, topic, reason)

        return CoachRecommendation(
            mode=mode,
            topic=topic,
            reason=reason,
            difficulty=difficulty,
            duration_minutes=duration,
            exercise_description=description,
        )

    def get_daily_plan(self) -> list[dict]:
        """
        Generate a daily practice plan with multiple short exercises.
        """
        profile = ProfileRepository.ensure_exists(self.db)
        total_minutes = profile.preferred_practice_duration or 15
        recent_sessions = SessionRepository.get_recent(self.db, limit=5)
        recurring_mistakes = MistakeRepository.get_recurring(self.db, min_frequency=2, limit=3)
        latest_scores = SkillScoreRepository.get_all_latest(self.db)

        plan = []

        # Allocate time across modes
        if total_minutes <= 5:
            # Very short session: just one exercise
            rec = self.recommend()
            plan.append({
                "mode": rec.mode,
                "topic": rec.topic,
                "duration_minutes": total_minutes,
                "description": rec.exercise_description,
            })
        elif total_minutes <= 10:
            # Short session: two exercises
            modes = self._get_varied_modes(recent_sessions, count=2)
            split = [total_minutes // 2, total_minutes - total_minutes // 2]
            for mode, dur in zip(modes, split):
                topic = self._quick_topic_for_mode(mode, recurring_mistakes, latest_scores)
                plan.append({
                    "mode": mode,
                    "topic": topic,
                    "duration_minutes": dur,
                    "description": f"{dur} min {mode} practice: {topic}",
                })
        else:
            # Normal session: three exercises
            modes = self._get_varied_modes(recent_sessions, count=3)
            splits = self._split_time(total_minutes, 3)
            for mode, dur in zip(modes, splits):
                topic = self._quick_topic_for_mode(mode, recurring_mistakes, latest_scores)
                plan.append({
                    "mode": mode,
                    "topic": topic,
                    "duration_minutes": dur,
                    "description": f"{dur} min {mode} practice: {topic}",
                })

        return plan

    def _pick_mode(self, recent_sessions) -> str:
        """Pick the best mode, ensuring variety."""
        recent_modes = [s.session_type for s in recent_sessions[:3]]

        # Count recent mode usage
        mode_counts = {"conversation": 0, "interview": 0, "confidence": 0}
        for m in recent_modes:
            if m in mode_counts:
                mode_counts[m] += 1

        # Pick the least-used mode
        return min(mode_counts, key=mode_counts.get)

    def _pick_focus(self, profile, recurring_mistakes, latest_scores, recent_summaries, mode) -> tuple[str, str]:
        """Pick a topic and reason based on weaknesses and goals."""

        # Priority 1: Recurring mistakes
        if recurring_mistakes:
            mistake = recurring_mistakes[0]
            if mode == "conversation":
                return (
                    f"Practice using correct {mistake.category}",
                    f"You've made this mistake {mistake.frequency} times: '{mistake.original_text[:40]}'",
                )
            elif mode == "confidence":
                return (
                    "Speak clearly without hesitation",
                    f"Recurring issue: {mistake.category} errors when speaking quickly",
                )

        # Priority 2: Lowest skill score
        if latest_scores:
            scores_dict = {s.skill_name: s.score for s in latest_scores}
            if scores_dict:
                weakest_skill = min(scores_dict, key=scores_dict.get)
                weakest_score = scores_dict[weakest_skill]
                if weakest_score < 6.0:
                    return (
                        f"Improve your {weakest_skill}",
                        f"Your {weakest_skill} score is {weakest_score}/10 — let's work on that",
                    )

        # Priority 3: Recent summary recommendations
        if recent_summaries:
            latest = recent_summaries[0]
            if latest.recommended_next_practice:
                return (latest.recommended_next_practice, "Based on your last session feedback")

        # Priority 4: Goal-based
        if mode == "interview" and profile.target_role:
            return (
                f"Mock interview for {profile.target_role}",
                "Practicing for your target role",
            )

        # Default
        defaults = {
            "conversation": ("General English practice", "Regular practice builds fluency"),
            "interview": ("Mock interview practice", "Stay sharp on interview skills"),
            "confidence": ("Speaking confidence drill", "Build confidence through practice"),
        }
        return defaults.get(mode, defaults["conversation"])

    def _pick_difficulty(self, latest_scores, recent_summaries) -> int:
        """Pick difficulty based on recent performance."""
        if recent_summaries:
            recent_scores = [s.overall_score for s in recent_summaries if s.overall_score]
            if recent_scores:
                avg = sum(recent_scores) / len(recent_scores)
                if avg >= 8.0:
                    return 4  # Doing great → harder
                elif avg >= 6.5:
                    return 3  # Normal
                elif avg >= 5.0:
                    return 2  # Struggling → easier
                else:
                    return 1  # Really struggling

        # Default: intermediate
        return 3

    def _get_varied_modes(self, recent_sessions, count: int) -> list[str]:
        """Get a varied list of modes, avoiding repetition."""
        all_modes = ["conversation", "interview", "confidence"]
        recent_modes = [s.session_type for s in recent_sessions[:2]]

        # Start with least-used
        mode_counts = {m: 0 for m in all_modes}
        for m in recent_modes:
            if m in mode_counts:
                mode_counts[m] += 1

        sorted_modes = sorted(all_modes, key=lambda m: mode_counts[m])
        return sorted_modes[:count]

    def _quick_topic_for_mode(self, mode, recurring_mistakes, latest_scores) -> str:
        """Quick topic selection for daily plan."""
        if mode == "confidence":
            return "Speaking clarity and directness"
        elif mode == "interview":
            return "Behavioral questions"
        else:
            if recurring_mistakes:
                return f"Focus on {recurring_mistakes[0].category}"
            return "Natural conversation"

    def _split_time(self, total: int, parts: int) -> list[int]:
        """Split time into roughly equal parts."""
        base = total // parts
        remainder = total % parts
        splits = [base] * parts
        for i in range(remainder):
            splits[i] += 1
        return splits

    def _build_description(self, mode: str, topic: str, reason: str) -> str:
        """Build a natural description of the exercise."""
        intros = {
            "conversation": "Let's have a conversation",
            "interview": "Let's do a mock interview",
            "confidence": "Let's practice your speaking confidence",
        }
        intro = intros.get(mode, "Let's practice")
        return f"{intro} — focusing on {topic.lower()}. {reason}"
