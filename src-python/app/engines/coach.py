"""Deterministic, evidence-aware coaching recommendations.

The decision logic is intentionally persistence-agnostic: callers supply a
bounded evidence bundle, so the same rules serve owner-scoped DynamoDB and the
legacy development SQLite schema without duplicating coaching behavior.
"""

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session as DBSession


@dataclass(frozen=True, slots=True)
class CoachEvidence:
    """Bounded, privacy-safe coaching signals; never raw transcript text."""

    target_role: str = ""
    preferred_practice_duration: int = 15
    # Completed practice modes, newest first.
    recent_modes: list[str] = field(default_factory=list)
    # Recent overall scores on the 0-10 scale, newest first.
    recent_scores: list[float] = field(default_factory=list)
    recommended_next_practice: str = ""
    # Each entry carries only {"category": str, "frequency": int}.
    recurring_mistakes: list[dict[str, Any]] = field(default_factory=list)
    # English-mechanics skill name -> 0-10 score.
    english_scores: dict[str, float] = field(default_factory=dict)

    @property
    def completed_count(self) -> int:
        return len(self.recent_modes)


def evidence_from_sql(db: DBSession) -> CoachEvidence:
    """Build coaching evidence from the legacy development SQLite schema."""
    from app.repositories import (
        MistakeRepository,
        ProfileRepository,
        SessionRepository,
        SkillScoreRepository,
        SummaryRepository,
    )

    profile = ProfileRepository.ensure_exists(db)
    sessions = SessionRepository.get_recent_completed(db, limit=5)
    summaries = SummaryRepository.get_recent_completed(db, limit=3)
    mistakes = MistakeRepository.get_recurring(db, min_frequency=2, limit=3)
    scores = [
        score for score in SkillScoreRepository.get_all_latest(db)
        if score.category == "english"
    ]
    return CoachEvidence(
        target_role=str(profile.target_role or ""),
        preferred_practice_duration=int(profile.preferred_practice_duration or 15),
        recent_modes=[str(session.session_type) for session in sessions],
        recent_scores=[
            float(summary.overall_score) for summary in summaries
            if summary.overall_score is not None
        ],
        recommended_next_practice=str(
            (summaries[0].recommended_next_practice if summaries else "") or ""
        ),
        recurring_mistakes=[
            {"category": str(mistake.category or ""), "frequency": int(mistake.frequency or 0)}
            for mistake in mistakes
        ],
        english_scores={str(score.skill_name): float(score.score) for score in scores},
    )


def evidence_from_owner(persistence: Any) -> CoachEvidence:
    """Build coaching evidence from one owner's DynamoDB surface."""
    profile = persistence.get_profile().values
    reports = persistence.recent_reports(limit=5)
    mistakes = persistence.recurring_mistakes(min_frequency=2, limit=3)
    english_scores: dict[str, float] = {}
    for report in reports:
        if report.get("mode") != "fundamentals":
            continue
        for name, value in dict(report.get("category_scores") or {}).items():
            if isinstance(value, (int, float)) and name not in english_scores:
                english_scores[str(name)] = round(float(value) / 10.0, 1)
        break
    return CoachEvidence(
        target_role=str(profile.get("target_role") or ""),
        preferred_practice_duration=int(profile.get("preferred_practice_duration") or 15),
        recent_modes=[str(report["mode"]) for report in reports if report.get("mode")],
        recent_scores=[
            round(float(report["overall_score"]) / 10.0, 1) for report in reports
            if report.get("overall_score") is not None
        ],
        recurring_mistakes=[
            {"category": str(mistake.get("category") or ""), "frequency": int(mistake.get("frequency") or 0)}
            for mistake in mistakes
        ],
        english_scores=english_scores,
    )


@dataclass
class CoachRecommendation:
    """A transparent, directly executable recommendation for a conversational mode."""

    mode: str  # conversation, interview, confidence
    topic: str
    reason: str
    difficulty: int  # Suggested prompt complexity, 1-5; not a session constraint.
    duration_minutes: int  # Suggested practice duration, not an enforced timer.
    exercise_description: str
    basis: str  # history, goal, baseline
    confidence: str  # strong, limited, starting
    evidence: list[dict]


class CoachBrain:
    """Choose one explainable next step from completed, local practice evidence.

    The coach deliberately recommends only the three modes that can start
    immediately without a document, scenario, or project setup step.
    """

    DIRECT_MODES = ("conversation", "interview", "confidence")

    def __init__(self, db: CoachEvidence | DBSession):
        # A raw SQLAlchemy session remains accepted as a development and test
        # convenience; production callers pass owner-scoped evidence.
        self._source = db

    @property
    def evidence_bundle(self) -> CoachEvidence:
        """Read evidence per call so later writes are always reflected."""
        if isinstance(self._source, DBSession):
            return evidence_from_sql(self._source)
        return self._source

    def recommend(self) -> CoachRecommendation:
        """Return an honest, executable recommendation and its decision basis."""
        bundle = self.evidence_bundle
        # Only English-mechanics signals participate in this generic coach. This
        # avoids presenting category scores from incompatible specialized rubrics
        # as a single universal skill signal.
        mode = self._pick_mode(bundle.recent_modes)
        topic, reason = self._pick_focus(bundle, mode)
        basis, confidence, evidence = self._build_evidence(bundle)
        difficulty = self._pick_difficulty(bundle.recent_scores)
        duration = max(5, min(bundle.preferred_practice_duration or 10, 30))

        return CoachRecommendation(
            mode=mode,
            topic=topic,
            reason=reason,
            difficulty=difficulty,
            duration_minutes=duration,
            exercise_description=self._build_description(mode, topic),
            basis=basis,
            confidence=confidence,
            evidence=evidence,
        )

    def get_daily_plan(self) -> list[dict]:
        """Generate a short, directly executable plan from completed practice."""
        bundle = self.evidence_bundle
        total_minutes = max(5, min(bundle.preferred_practice_duration or 15, 30))
        recent_sessions = bundle.recent_modes
        recurring_mistakes = bundle.recurring_mistakes
        latest_scores = bundle.english_scores

        plan = []
        if total_minutes <= 5:
            rec = self.recommend()
            plan.append({
                "mode": rec.mode,
                "topic": rec.topic,
                "duration_minutes": total_minutes,
                "description": rec.exercise_description,
                "basis": rec.basis,
            })
        elif total_minutes <= 10:
            durations = [total_minutes // 2, total_minutes - total_minutes // 2]
            for mode, duration in zip(self._get_varied_modes(recent_sessions, count=2), durations):
                topic = self._quick_topic_for_mode(mode, recurring_mistakes, latest_scores)
                plan.append({
                    "mode": mode,
                    "topic": topic,
                    "duration_minutes": duration,
                    "description": f"{duration}-minute {mode} practice focused on {topic.lower()}.",
                    "basis": "history" if recent_sessions else "baseline",
                })
        else:
            for mode, duration in zip(
                self._get_varied_modes(recent_sessions, count=3),
                self._split_time(total_minutes, 3),
            ):
                topic = self._quick_topic_for_mode(mode, recurring_mistakes, latest_scores)
                plan.append({
                    "mode": mode,
                    "topic": topic,
                    "duration_minutes": duration,
                    "description": f"{duration}-minute {mode} practice focused on {topic.lower()}.",
                    "basis": "history" if recent_sessions else "baseline",
                })
        return plan

    def _build_evidence(self, bundle: CoachEvidence) -> tuple[str, str, list[dict]]:
        """Return privacy-safe local evidence; never include transcript excerpts."""
        count = bundle.completed_count
        if count:
            evidence = [{
                "kind": "completed_practice",
                "label": f"Uses your {count} most recent completed practice attempt{'' if count == 1 else 's'}.",
            }]
            if bundle.recommended_next_practice:
                evidence.append({
                    "kind": "recent_feedback",
                    "label": "Your latest completed feedback identified a next practice focus.",
                })
            if bundle.recurring_mistakes:
                mistake = bundle.recurring_mistakes[0]
                evidence.append({
                    "kind": "recurring_pattern",
                    "label": f"A {mistake['category']} correction pattern has appeared {mistake['frequency']} times.",
                })
            return "history", "strong" if count >= 3 else "limited", evidence

        if bundle.target_role:
            return "goal", "limited", [{
                "kind": "profile_goal",
                "label": "This starter reflects the role you selected in your profile.",
            }]

        return "baseline", "starting", [{
            "kind": "baseline",
            "label": "No completed practice is available yet. This is a starter, not a diagnosis.",
        }]

    def _pick_mode(self, recent_modes: list[str]) -> str:
        """Pick the least-recently used directly launchable format."""
        mode_counts = {mode: 0 for mode in self.DIRECT_MODES}
        for mode in recent_modes[:3]:
            if mode in mode_counts:
                mode_counts[mode] += 1
        return min(mode_counts, key=mode_counts.get)

    def _pick_focus(self, bundle: CoachEvidence, mode: str) -> tuple[str, str]:
        """Choose a focused topic without exposing raw private utterances."""
        if bundle.recurring_mistakes:
            category = bundle.recurring_mistakes[0]["category"]
            if mode == "conversation":
                return (
                    f"Use accurate {category} in a natural conversation",
                    f"A recurring {category} pattern is worth practising deliberately.",
                )
            if mode == "confidence":
                return (
                    "Speak clearly and pause between ideas",
                    f"Use a slower, deliberate delivery while you practise {category} accuracy.",
                )

        if bundle.english_scores:
            skill_name = min(bundle.english_scores, key=lambda name: bundle.english_scores[name])
            if bundle.english_scores[skill_name] < 6.0:
                return (
                    f"Strengthen {skill_name}",
                    f"Your current English-mechanics feedback points to {skill_name} as a useful focus.",
                )

        if bundle.recommended_next_practice:
            return (
                bundle.recommended_next_practice,
                "Continue the next step identified after your latest completed practice.",
            )

        if mode == "interview" and bundle.target_role:
            return (
                f"Explain your experience for a {bundle.target_role} role",
                "Use a short interview rehearsal to practise your stated career goal.",
            )

        defaults = {
            "conversation": ("Introduce yourself and one recent achievement", "Build a speaking baseline with a natural, low-pressure conversation."),
            "interview": ("Answer a focused behavioural interview question", "Practise a clear, structured example you can reuse in interviews."),
            "confidence": ("Share one idea with calm pacing", "Build confident delivery through one short, deliberate speaking challenge."),
        }
        return defaults[mode]

    def _pick_difficulty(self, recent_scores: list[float]) -> int:
        """Suggest prompt complexity from only completed-session feedback."""
        scores = [score for score in recent_scores if score is not None]
        if scores:
            average = sum(scores) / len(scores)
            if average >= 8.0:
                return 4
            if average >= 6.5:
                return 3
            if average >= 5.0:
                return 2
            return 1
        return 3

    def _get_varied_modes(self, recent_modes: list[str], count: int) -> list[str]:
        mode_counts = {mode: 0 for mode in self.DIRECT_MODES}
        for mode in recent_modes[:2]:
            if mode in mode_counts:
                mode_counts[mode] += 1
        return sorted(self.DIRECT_MODES, key=lambda mode: mode_counts[mode])[:count]

    def _quick_topic_for_mode(self, mode, recurring_mistakes, latest_scores) -> str:
        if mode == "confidence":
            return "Clear pacing and direct delivery"
        if mode == "interview":
            return "A concise behavioural interview answer"
        if recurring_mistakes:
            return f"Accurate {recurring_mistakes[0]['category']} in natural answers"
        if latest_scores:
            skill_name = min(latest_scores, key=lambda name: latest_scores[name])
            return f"Strengthen {skill_name} through natural conversation"
        return "A natural conversation about your day"

    @staticmethod
    def _split_time(total: int, parts: int) -> list[int]:
        base, remainder = divmod(total, parts)
        return [base + (1 if index < remainder else 0) for index in range(parts)]

    @staticmethod
    def _build_description(mode: str, topic: str) -> str:
        intros = {
            "conversation": "Have a natural, responsive conversation",
            "interview": "Answer one realistic interview prompt aloud",
            "confidence": "Deliver one short speaking challenge with intention",
        }
        return f"{intros[mode]} — focus on {topic.lower()}."
