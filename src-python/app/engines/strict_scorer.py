"""
Strict Scorer.

Shared 0-100 scoring engine used by Presentation Mode and Resume Interview Mode.

Produces:
- Per-category scores (0-100)
- Overall score (0-100)
- Top-3 concrete improvement actions
- Strengths
- A confidence upskilling note

Persists results to:
- StrictReport (the full report)
- SkillScore (category scores mapped to the 0-10 scale for progress charts)
- Profile weaknesses (top actions feed accumulating upskilling suggestions)

The scoring prompt is deliberately STRICT: it deducts for filler words,
vagueness, weak structure, low confidence, and missed coverage. No generous
scores.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy.orm import Session as DBSession

from app.llm_client import LLMClient
from app.repositories import (
    StrictReportRepository,
    SkillScoreRepository,
    ProfileRepository,
    MistakeRepository,
)


# Category definitions per mode. Category keys are stable identifiers.
PRESENTATION_CATEGORIES = {
    "structure": "Logical flow, clear opening/body/closing, smooth transitions",
    "clarity": "Clear explanations, easy to follow, no rambling",
    "delivery_confidence": "Assertive, steady, engaging delivery — not hesitant",
    "grammar": "Grammatical correctness of spoken sentences (tense, articles, agreement)",
    "pronunciation": "Clear articulation; few unclear/garbled or stumbled words",
    "pace": "Appropriate speaking pace (~110-160 wpm) — not rushed, not dragging",
    "filler_control": "Few filler words (um, uh, like, basically). More fillers = lower score",
    "slide_coverage": "Covered the actual content of the slides accurately",
    "engagement": "Compelling, holds attention, uses examples/emphasis",
    "qa_handling": "Handled audience questions with clear, confident, relevant answers",
}

INTERVIEW_CATEGORIES = {
    "resume_relevance": "Answers grounded in the candidate's actual resume/experience",
    "structure_star": "Well-structured answers (STAR: Situation, Task, Action, Result)",
    "technical_depth": "Demonstrated genuine depth on technical/domain topics",
    "communication": "Clear, concise, professional communication",
    "grammar": "Grammatical correctness of spoken answers (tense, articles, agreement)",
    "pronunciation": "Clear articulation; few unclear/garbled or stumbled words",
    "pace": "Appropriate speaking pace (~110-160 wpm) — not rushed, not dragging",
    "confidence": "Confident, composed delivery — handled pressure well",
    "professionalism": "Professional tone, courtesy, and interview etiquette",
}

# Fundamentals mode: focused purely on core spoken-English mechanics.
FUNDAMENTALS_CATEGORIES = {
    "grammar": "Grammatical correctness (verb tense, articles, subject-verb agreement, prepositions)",
    "pronunciation": "Clear articulation; few unclear/garbled/stumbled words",
    "pace": "Speaking pace (~110-160 wpm ideal) — steady, not rushed or dragging",
    "fluency": "Smooth flow with few fillers, hesitations, restarts, or long pauses",
    "vocabulary": "Range and accuracy of word choice",
    "clarity": "Overall intelligibility and ease of understanding",
}

# Social Confidence mode: charisma and connection in social conversations.
SOCIAL_CATEGORIES = {
    "confidence": "Self-assured and relaxed — not needy, hesitant, or over-eager",
    "warmth": "Friendly, likable, genuine — makes the other person comfortable",
    "humor": "Light, playful, well-timed humor (not forced or trying too hard)",
    "conversation_flow": "Keeps it flowing — asks good questions, doesn't interview or monologue",
    "active_listening": "Builds on what the other person said; shows genuine interest",
    "delivery": "Steady pace, few fillers, clear and easy to listen to",
}

# Project Presentation & Defense mode: presenting and defending a project under pressure.
PROJECT_DEFENSE_CATEGORIES = {
    "understanding_depth": "Genuine, deep understanding of the project and its details",
    "defense_of_decisions": "Justifies design/approach choices with sound reasoning",
    "technical_credibility": "Answers hold up technically; no hand-waving or bluffing",
    "clarity": "Explains the project clearly and concisely to the panel",
    "handling_pressure": "Stays composed and confident under tough, adversarial questions",
}


@dataclass
class StrictScore:
    """Result of strict scoring."""
    overall_score: float = 0.0  # 0-100
    category_scores: dict[str, float] = field(default_factory=dict)  # 0-100 each
    top_actions: list[str] = field(default_factory=list)
    strengths: list[str] = field(default_factory=list)
    confidence_note: str = ""
    summary: str = ""
    corrected_examples: list[dict] = field(default_factory=list)  # [{you_said, better, why}]
    metrics: dict = field(default_factory=dict)  # raw acoustic metrics for the UI
    green_flags: list[str] = field(default_factory=list)   # social mode
    red_flags: list[str] = field(default_factory=list)     # social mode
    poke_holes: list[str] = field(default_factory=list)    # project-defense mode
    # Social coached-rehearsal extras (returned to UI, not persisted).
    moments: list[dict] = field(default_factory=list)      # [{type, you_said, what_happened, why, better, skill}]
    objective_met: dict = field(default_factory=dict)      # {met: bool, note}
    skills: dict = field(default_factory=dict)             # {strongest:{name,score,why}, improve:{name,score,why}}
    real_life_challenge: str = ""                          # one small real-world challenge


PRESENTATION_SCORING_PROMPT = """You are a STRICT presentation coach evaluating a spoken presentation. You do NOT give generous scores. You judge like a demanding professional coach.

THE PRESENTATION SLIDES (what the presenter was supposed to cover):
{slides_summary}

THE PRESENTER'S SPOKEN DELIVERY (transcribed from voice):
{delivery_text}

AUDIENCE Q&A (questions asked and the presenter's answers):
{qa_text}

MEASURED DELIVERY METRICS (from the actual audio — use these for pace/pronunciation/fluency):
{metrics_block}

Score EACH category from 0-100. BE STRICT:
- Use the MEASURED METRICS above to judge pace (wpm), pronunciation (unclear/garbled/stumbled words), and filler control — do not guess these.
- Deduct heavily for filler words, hesitation, grammar errors, vague statements, poor structure.
- Deduct for not covering the slide content.
- A weak, rambling, or hesitant delivery should score in the 30-55 range.
- Only genuinely excellent, confident, well-structured delivery earns 80+.

CATEGORIES:
{category_definitions}

Return JSON:
{{
    "category_scores": {{ {category_keys} }},
    "overall_score": 0-100 (weighted holistic judgment, not just an average),
    "top_actions": ["exactly 3 concrete, specific things to improve, most impactful first"],
    "strengths": ["1-3 genuine strengths, or empty if none"],
    "confidence_note": "One honest sentence on how to sound more confident next time",
    "summary": "2-3 sentence honest overall assessment"
}}

Return ONLY valid JSON. Every category in category_scores must be present with a number 0-100."""


INTERVIEW_SCORING_PROMPT = """You are a STRICT interview panel evaluator at a competitive company. You do NOT give generous scores. You judge like a demanding hiring manager.

THE CANDIDATE'S RESUME (context):
{resume_summary}

THE INTERVIEW TRANSCRIPT (interviewer questions and candidate answers):
{transcript_text}

MEASURED DELIVERY METRICS (from the actual audio — use these for pace/pronunciation/grammar signals):
{metrics_block}

Score EACH category from 0-100. BE STRICT:
- Use the MEASURED METRICS above to judge pace (wpm) and pronunciation (unclear/garbled/stumbled words) — do not guess these.
- Deduct heavily for vague answers, no concrete examples, weak structure, rambling, grammar errors.
- Deduct for answers not backed by the resume/experience.
- Deduct for low confidence, filler words, or evasive answers.
- A mediocre candidate should score in the 35-55 range.
- Only strong, specific, well-structured, confident answers earn 80+.

CATEGORIES:
{category_definitions}

Return JSON:
{{
    "category_scores": {{ {category_keys} }},
    "overall_score": 0-100 (weighted holistic hiring judgment, not just an average),
    "top_actions": ["exactly 3 concrete, specific things to improve, most impactful first"],
    "strengths": ["1-3 genuine strengths, or empty if none"],
    "confidence_note": "One honest sentence on how to come across as more confident and hireable",
    "summary": "2-3 sentence honest hiring assessment"
}}

Return ONLY valid JSON. Every category in category_scores must be present with a number 0-100."""


FUNDAMENTALS_SCORING_PROMPT = """You are a STRICT but supportive English speaking coach. You just listened to someone speak freely. Judge their core spoken-English fundamentals like an expert human coach — precise, honest, and specific.

WHAT THEY SPOKE (transcribed from voice):
{delivery_text}

MEASURED DELIVERY METRICS (from the actual audio — trust these for pace/pronunciation/fluency):
{metrics_block}

Score EACH category from 0-100. BE STRICT and use the METRICS:
- grammar: find real grammar errors in what they said (tense, articles, agreement, prepositions). Deduct per error.
- pronunciation: use the "unclear/garbled/stumbled words" metric — more unclear words = lower score.
- pace: use the measured wpm. Ideal ~110-160 wpm. Too slow or too fast loses points.
- fluency: use filler count, hedging, stumbles, and long pauses. Choppy speech scores low.
- A hesitant, error-filled, or halting delivery should score in the 30-55 range.
- Only genuinely clear, correct, well-paced, fluent speech earns 80+.

CATEGORIES:
{category_definitions}

Return JSON:
{{
    "category_scores": {{ {category_keys} }},
    "overall_score": 0-100 (weighted holistic judgment, not just an average),
    "top_actions": ["exactly 3 concrete, specific things to improve, most impactful first"],
    "strengths": ["1-3 genuine strengths, or empty if none"],
    "confidence_note": "One honest, encouraging sentence on how to speak more confidently",
    "summary": "2-3 sentence honest assessment written like a human coach talking to the learner",
    "corrected_examples": [
        {{"you_said": "exact phrase with an error", "better": "corrected version", "why": "brief reason"}}
    ]
}}

Include up to 4 corrected_examples for the most important grammar/word-choice fixes (empty list if none).
Return ONLY valid JSON. Every category in category_scores must be present with a number 0-100."""


SOCIAL_SCORING_PROMPT = """You are a warm, honest social-skills and charisma coach. You just observed a practice social conversation. Judge how the user came across — like a supportive friend who's great at connecting with people. Be encouraging but honest; this is coaching, not an exam.

THE SCENARIO: {scenario}
THE SESSION OBJECTIVE THE USER WAS GIVEN: {objective}
THE CONVERSATION (the user is "You"; the other person is the persona):
{transcript_text}

MEASURED DELIVERY METRICS (from the audio):
{metrics_block}

Score EACH category 0-100. Be honest but encouraging:
- Reward genuine confidence, warmth, playful humor, good questions, listening, callbacks, and sharing about themselves (self-disclosure).
- Deduct for neediness, over-eagerness, interviewing (question after question), monologuing, or ignoring what the other person said.
- Keep it healthy and respectful — good social skills are about genuine connection, never manipulation.

MOMENTS: Pick the 2-3 MOST INSTRUCTIVE moments from the conversation — real turning points, not filler. For each, quote the user's ACTUAL words. Types: "great" (worked well), "improve" (okay but could be stronger), "missed" (a missed opportunity). Explain the charisma skill involved and, for improve/missed, give a natural better line (something a real person would actually say — not cheesy).

CATEGORIES:
{category_definitions}

Return JSON:
{{
    "category_scores": {{ {category_keys} }},
    "overall_score": 0-100 (holistic "how well did they connect" judgment),
    "green_flags": ["2-4 charming/effective things the user did"],
    "red_flags": ["1-3 things that came across poorly, empty if none"],
    "moments": [
        {{
            "type": "great | improve | missed",
            "you_said": "the user's actual line, quoted",
            "what_happened": "how the persona reacted / the effect it had",
            "why": "the charisma principle — why it worked or didn't",
            "better": "a natural better line (only for improve/missed; empty string for great)",
            "skill": "the skill involved, e.g. Playful banter, Storytelling, Active listening, Asking good questions, Callbacks, Self-disclosure"
        }}
    ],
    "objective_met": {{"met": true or false, "note": "one sentence on how they did against the objective"}},
    "skills": {{
        "strongest": {{"name": "skill name", "score": 0-100, "why": "one sentence"}},
        "improve": {{"name": "skill name", "score": 0-100, "why": "one sentence"}}
    }},
    "real_life_challenge": "ONE small, specific, realistic thing to try in a real conversation this week, tied to their weakest skill",
    "top_actions": ["exactly 3 specific things to improve, most impactful first"],
    "strengths": ["1-3 genuine strengths"],
    "confidence_note": "One encouraging sentence on how to come across more confident and likable",
    "summary": "2-3 sentence honest, friendly assessment"
}}

Return ONLY valid JSON. Every category must be present with a number 0-100. Include 2-3 moments."""


PROJECT_DEFENSE_SCORING_PROMPT = """You are a tough but fair evaluation panel that just heard someone present and defend their project under adversarial questioning. Judge how well they presented AND held up under pressure.

PROJECT CONTEXT:
{project_summary}

PANEL TYPE: {panel_type}

THE FULL SESSION (presentation + the grilling Q&A):
{transcript_text}

MEASURED DELIVERY METRICS (from the audio):
{metrics_block}

Score EACH category 0-100. Be STRICT:
- Reward deep understanding, well-justified decisions, technically sound answers, clarity, and composure under pressure.
- Deduct heavily for hand-waving, bluffing, vague answers, inability to justify choices, or crumbling under tough questions.

CATEGORIES:
{category_definitions}

Return JSON:
{{
    "category_scores": {{ {category_keys} }},
    "overall_score": 0-100 (holistic judgment of presentation + defense),
    "poke_holes": ["2-4 weakest points in the project/answers that a panel would attack — so they can prepare"],
    "top_actions": ["exactly 3 specific things to improve, most impactful first"],
    "strengths": ["1-3 genuine strengths"],
    "confidence_note": "One sentence on how to defend the project more convincingly",
    "summary": "2-3 sentence honest assessment"
}}

Return ONLY valid JSON. Every category must be present with a number 0-100."""


class StrictScorer:
    """
    Strict 0-100 scorer for presentation and resume-interview sessions.
    """

    def __init__(self, db: DBSession, llm: Optional[LLMClient] = None):
        self.db = db
        self.llm = llm or LLMClient()

    def score_presentation(
        self,
        session_id: int,
        slides_summary: str,
        delivery_text: str,
        qa_text: str = "",
        metrics_block: str = "",
        metrics: Optional[dict] = None,
    ) -> StrictScore:
        """Score a presentation delivery + Q&A."""
        category_defs = "\n".join(
            f"- {k}: {v}" for k, v in PRESENTATION_CATEGORIES.items()
        )
        category_keys = ", ".join(f'"{k}": 0' for k in PRESENTATION_CATEGORIES)

        prompt = PRESENTATION_SCORING_PROMPT.format(
            slides_summary=slides_summary or "(not provided)",
            delivery_text=delivery_text or "(no delivery recorded)",
            qa_text=qa_text or "(no Q&A)",
            metrics_block=metrics_block or "(no measured metrics available)",
            category_definitions=category_defs,
            category_keys=category_keys,
        )

        score = self._run_scoring(prompt, list(PRESENTATION_CATEGORIES.keys()))
        if metrics:
            score.metrics = metrics
        self._persist(session_id, "presentation", score)
        return score

    def score_interview(
        self,
        session_id: int,
        resume_summary: str,
        transcript_text: str,
        metrics_block: str = "",
        metrics: Optional[dict] = None,
    ) -> StrictScore:
        """Score a resume-based interview transcript."""
        category_defs = "\n".join(
            f"- {k}: {v}" for k, v in INTERVIEW_CATEGORIES.items()
        )
        category_keys = ", ".join(f'"{k}": 0' for k in INTERVIEW_CATEGORIES)

        prompt = INTERVIEW_SCORING_PROMPT.format(
            resume_summary=resume_summary or "(not provided)",
            transcript_text=transcript_text or "(no transcript)",
            metrics_block=metrics_block or "(no measured metrics available)",
            category_definitions=category_defs,
            category_keys=category_keys,
        )

        score = self._run_scoring(prompt, list(INTERVIEW_CATEGORIES.keys()))
        if metrics:
            score.metrics = metrics
        self._persist(session_id, "resume_interview", score)
        return score

    def score_fundamentals(
        self,
        session_id: int,
        delivery_text: str,
        metrics_block: str = "",
        metrics: Optional[dict] = None,
    ) -> StrictScore:
        """Score core spoken-English fundamentals (grammar, pronunciation, pace, fluency)."""
        category_defs = "\n".join(
            f"- {k}: {v}" for k, v in FUNDAMENTALS_CATEGORIES.items()
        )
        category_keys = ", ".join(f'"{k}": 0' for k in FUNDAMENTALS_CATEGORIES)

        prompt = FUNDAMENTALS_SCORING_PROMPT.format(
            delivery_text=delivery_text or "(no speech recorded)",
            metrics_block=metrics_block or "(no measured metrics available)",
            category_definitions=category_defs,
            category_keys=category_keys,
        )

        score = self._run_scoring(prompt, list(FUNDAMENTALS_CATEGORIES.keys()))
        if metrics:
            score.metrics = metrics
        self._persist(session_id, "fundamentals", score)
        return score

    def score_social(
        self,
        session_id: int,
        scenario: str,
        transcript_text: str,
        metrics_block: str = "",
        metrics: Optional[dict] = None,
        objective: str = "",
    ) -> StrictScore:
        """Score a social-confidence roleplay conversation."""
        category_defs = "\n".join(f"- {k}: {v}" for k, v in SOCIAL_CATEGORIES.items())
        category_keys = ", ".join(f'"{k}": 0' for k in SOCIAL_CATEGORIES)

        prompt = SOCIAL_SCORING_PROMPT.format(
            scenario=scenario or "A social conversation",
            objective=objective or "(no specific objective)",
            transcript_text=transcript_text or "(no conversation)",
            metrics_block=metrics_block or "(no measured metrics available)",
            category_definitions=category_defs,
            category_keys=category_keys,
        )

        score = self._run_scoring(prompt, list(SOCIAL_CATEGORIES.keys()))
        if metrics:
            score.metrics = metrics
        self._persist(session_id, "social", score)
        return score

    def score_project_defense(
        self,
        session_id: int,
        project_summary: str,
        panel_type: str,
        transcript_text: str,
        metrics_block: str = "",
        metrics: Optional[dict] = None,
    ) -> StrictScore:
        """Score a project presentation + adversarial defense session."""
        category_defs = "\n".join(f"- {k}: {v}" for k, v in PROJECT_DEFENSE_CATEGORIES.items())
        category_keys = ", ".join(f'"{k}": 0' for k in PROJECT_DEFENSE_CATEGORIES)

        prompt = PROJECT_DEFENSE_SCORING_PROMPT.format(
            project_summary=project_summary or "(not provided)",
            panel_type=panel_type or "general",
            transcript_text=transcript_text or "(no session)",
            metrics_block=metrics_block or "(no measured metrics available)",
            category_definitions=category_defs,
            category_keys=category_keys,
        )

        score = self._run_scoring(prompt, list(PROJECT_DEFENSE_CATEGORIES.keys()))
        if metrics:
            score.metrics = metrics
        self._persist(session_id, "project_defense", score)
        return score

    def _run_scoring(self, prompt: str, expected_categories: list[str]) -> StrictScore:
        """Call the LLM and parse the strict scoring result."""
        raw = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are a strict, precise scoring tool. Return only valid JSON.",
            max_tokens=2200,  # larger to fit social moments + skills without truncation
            temperature=0.2,  # Low temperature for consistent, strict scoring
        )

        data = self._parse(raw)

        # Normalize category scores — ensure all expected categories present
        raw_scores = data.get("category_scores", {})
        category_scores: dict[str, float] = {}
        for cat in expected_categories:
            val = raw_scores.get(cat, 50)
            try:
                category_scores[cat] = max(0.0, min(100.0, float(val)))
            except (TypeError, ValueError):
                category_scores[cat] = 50.0

        # Overall: use provided, else average of categories
        overall = data.get("overall_score")
        try:
            overall = max(0.0, min(100.0, float(overall)))
        except (TypeError, ValueError):
            overall = (
                sum(category_scores.values()) / len(category_scores)
                if category_scores else 50.0
            )

        top_actions = data.get("top_actions", [])[:3]
        if not top_actions:
            top_actions = ["Keep practicing to build fluency and structure."]

        return StrictScore(
            overall_score=round(overall, 1),
            category_scores={k: round(v, 1) for k, v in category_scores.items()},
            top_actions=top_actions,
            strengths=data.get("strengths", [])[:3],
            confidence_note=data.get("confidence_note", ""),
            summary=data.get("summary", ""),
            corrected_examples=data.get("corrected_examples", [])[:5],
            green_flags=data.get("green_flags", [])[:4],
            red_flags=data.get("red_flags", [])[:3],
            poke_holes=data.get("poke_holes", [])[:4],
            moments=self._clean_moments(data.get("moments", [])),
            objective_met=self._clean_objective_met(data.get("objective_met")),
            skills=self._clean_skills(data.get("skills")),
            real_life_challenge=str(data.get("real_life_challenge", "") or ""),
        )

    @staticmethod
    def _clean_moments(val) -> list[dict]:
        allowed = {"great", "improve", "missed"}
        out: list[dict] = []
        if isinstance(val, list):
            for m in val:
                if not isinstance(m, dict):
                    continue
                mtype = str(m.get("type", "") or "").strip().lower()
                if mtype not in allowed:
                    mtype = "improve"
                said = str(m.get("you_said", "") or "").strip()
                if not said:
                    continue
                out.append({
                    "type": mtype,
                    "you_said": said,
                    "what_happened": str(m.get("what_happened", "") or ""),
                    "why": str(m.get("why", "") or ""),
                    "better": str(m.get("better", "") or ""),
                    "skill": str(m.get("skill", "") or ""),
                })
        return out[:3]

    @staticmethod
    def _clean_objective_met(val) -> dict:
        if isinstance(val, dict):
            return {"met": bool(val.get("met", False)), "note": str(val.get("note", "") or "")}
        return {}

    @staticmethod
    def _clean_skills(val) -> dict:
        def one(d):
            if not isinstance(d, dict):
                return {}
            try:
                sc = max(0.0, min(100.0, float(d.get("score", 0))))
            except (TypeError, ValueError):
                sc = 0.0
            return {"name": str(d.get("name", "") or ""), "score": round(sc, 1), "why": str(d.get("why", "") or "")}
        if isinstance(val, dict):
            out = {}
            if val.get("strongest"):
                out["strongest"] = one(val.get("strongest"))
            if val.get("improve"):
                out["improve"] = one(val.get("improve"))
            return out
        return {}

    def _persist(self, session_id: int, mode: str, score: StrictScore) -> None:
        """Persist the report and feed into progress tracking."""
        # 1. Save the full strict report
        StrictReportRepository.create(
            self.db,
            session_id=session_id,
            mode=mode,
            overall_score=score.overall_score,
            category_scores=score.category_scores,
            top_actions=score.top_actions,
            strengths=score.strengths,
            confidence_note=score.confidence_note,
            summary=score.summary,
        )

        # 2. Map category scores into SkillScore (0-10 scale) for progress charts
        category_map = {
            "presentation": "public_speaking",
            "resume_interview": "interview",
            "fundamentals": "english",
            "social": "communication",
            "project_defense": "public_speaking",
        }
        category = category_map.get(mode, "english")
        for skill_name, val in score.category_scores.items():
            SkillScoreRepository.record(
                self.db,
                skill_name=skill_name,
                category=category,
                score=round(val / 10.0, 1),  # 0-100 → 0-10
                session_id=session_id,
            )
        # Also record an overall score for this mode
        SkillScoreRepository.record(
            self.db,
            skill_name=f"{mode}_overall",
            category=category,
            score=round(score.overall_score / 10.0, 1),
            session_id=session_id,
        )

        # 3. Feed top actions into profile weaknesses (accumulating upskilling list)
        try:
            profile = ProfileRepository.ensure_exists(self.db)
            current = list(profile.weaknesses or [])
            for action in score.top_actions:
                tag = f"[{mode}] {action}"
                if tag not in current:
                    current.append(tag)
            # Keep the most recent 15 weaknesses
            ProfileRepository.update(self.db, weaknesses=current[-15:])
        except Exception:
            # Non-fatal — scoring should still return even if profile update fails
            pass

    def _parse(self, raw: str) -> dict:
        """Parse LLM JSON response, tolerating code fences and stray text."""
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
        return {}
