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
    MIN_PARTICIPANT_WORDS,
    MIN_PARTICIPANT_SPEAKING_SECONDS,
)


# Category definitions per mode. Category keys are stable identifiers.
PRESENTATION_CORE_CATEGORIES = {
    "structure": "Logical flow, clear opening/body/closing, smooth transitions",
    "clarity": "Clear explanations, easy to follow, no rambling",
    "delivery_confidence": "Assertive, steady, engaging delivery — not hesitant",
    "grammar": "Grammatical correctness of spoken sentences (tense, articles, agreement)",
    "pronunciation": "Clear articulation; few unclear/garbled or stumbled words",
    "pace": "Appropriate speaking pace (~110-160 wpm) — not rushed, not dragging",
    "filler_control": "Few filler words (um, uh, like, basically). More fillers = lower score",
    "slide_coverage": "Covered the actual content of the slides accurately",
    "engagement": "Compelling, holds attention, uses examples/emphasis",
}

PRESENTATION_CATEGORIES = {
    **PRESENTATION_CORE_CATEGORIES,
    "qa_handling": "Handled audience questions with clear, confident, relevant answers (not assessed when Q&A was skipped)",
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

ADAPTIVE_INTERVIEW_CATEGORIES = {
    "role_relevance": "Answers demonstrate fit for the target role and supplied context",
    "answer_structure": "Answers are organized, direct, and use concrete situation/action/result structure when appropriate",
    "evidence_specificity": "Claims include specific personal actions, examples, outcomes, and measurable evidence",
    "reasoning_depth": "Reasoning explains assumptions, trade-offs, and why decisions were made",
    "adaptability": "Candidate responds constructively to probes, challenge, and changing difficulty",
    "communication": "Clear, concise, professional spoken communication",
    "grammar": "Grammatical correctness of spoken answers",
    "pronunciation": "Clear articulation grounded in recorded speech signals",
    "pace": "Appropriate speaking pace grounded in measured audio",
    "confidence": "Composed, credible, appropriately assertive delivery",
    "professionalism": "Professional tone, judgment, and interview etiquette",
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


# Group Discussion mode: how the user performs in a placement/MBA-style GD.
GROUP_DISCUSSION_CATEGORIES = {
    "content": "Depth, relevance, and structure of points — substance and examples, not noise",
    "assertiveness": "Enters early and firmly, holds ground under cross-talk — assertive, never aggressive",
    "communication": "Clear, fluent, confident expression that is easy to follow",
    "listening_reference": "Acknowledges and builds on others' points; refers to participants by name; not a monologue",
    "contribution": "Stays engaged throughout, contributes enough, and attempts to steer or summarise",
}


class ScoreValidationError(ValueError):
    """Raised when a scorer response cannot support an evidence-based report."""


@dataclass
class StrictScore:
    """Result of strict scoring."""
    overall_score: float = 0.0  # 0-100
    category_scores: dict[str, Optional[float]] = field(default_factory=dict)  # 0-100 each; optional sections may be unassessed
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
    vocabulary_recommendations: list[dict] = field(default_factory=list)
    communication_dimensions: dict[str, dict] = field(default_factory=dict)


PRESENTATION_SCORING_PROMPT = """You are a STRICT presentation coach evaluating a spoken presentation. You do NOT give generous scores. You judge like a demanding professional coach.

THE PRESENTATION SLIDES (what the presenter was supposed to cover):
{slides_summary}

THE PRESENTER'S SPOKEN DELIVERY (transcribed from voice):
{delivery_text}

AUDIENCE Q&A (questions asked and the presenter's answers):
{qa_text}

AUDIENCE Q&A STATUS: {qa_status}
- When Q&A was skipped, set qa_handling to null. Do not infer or invent a Q&A score.
- When Q&A was completed, score qa_handling numerically from the recorded answers.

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


ADAPTIVE_INTERVIEW_SCORING_PROMPT = """You are a strict hiring-panel evaluator scoring a completed adaptive spoken interview.

INTERVIEW BLUEPRINT:
{blueprint_summary}

INTERVIEW TRANSCRIPT:
{transcript_text}

ORCHESTRATOR EVIDENCE (OBSERVED is direct; INFERRED is tentative; UNKNOWN is absent):
{evidence_summary}

MEASURED CANDIDATE SPEECH METRICS:
{metrics_block}

Score only supported evidence. Use null only when a category genuinely cannot be assessed from this completed interview. Do not convert UNKNOWN or INFERRED evidence into facts. Ground pronunciation and pace in measured metrics.

CATEGORIES:
{category_definitions}

Return ONLY valid JSON:
{{
  "category_scores": {{ {category_keys} }},
  "overall_score": 0-100,
  "top_actions": ["exactly 3 concrete actions"],
  "strengths": ["1-3 evidence-backed strengths"],
  "confidence_note": "one specific sentence",
  "summary": "2-3 sentence strict hiring assessment"
}}
Every listed category must be present with a numeric score unless it is genuinely unassessed."""


FUNDAMENTALS_SCORING_PROMPT = """You are a STRICT but supportive English speaking coach. Judge grammar, pace, fluency, vocabulary, and clarity from the canonical Sarvam transcript and measured local metrics.

CANONICAL SARVAM TRANSCRIPT:
{delivery_text}

MEASURED LOCAL DELIVERY METRICS:
{metrics_block}

AZURE PRONUNCIATION EVIDENCE (authoritative when available; never rewrite its score):
{pronunciation_block}

TOPIC:
{topic}

Score grammar, pace, fluency, vocabulary, and clarity from 0-100. The pronunciation field MUST be null; application code owns that category. Do not infer pronunciation from transcript spelling. Be strict and grounded.

Return JSON:
{{
    "category_scores": {{ {category_keys} }},
    "overall_score": 0-100,
    "top_actions": ["exactly 3 concrete improvements"],
    "strengths": ["1-3 genuine strengths"],
    "confidence_note": "one encouraging sentence",
    "summary": "2-3 sentence honest assessment",
    "corrected_examples": [
        {{"you_said": "exact phrase", "better": "correction", "why": "brief reason"}}
    ],
    "communication_dimensions": {{
        "grammar": {{"score": 0-100, "feedback": "specific transcript-grounded observation"}},
        "vocabulary": {{"score": 0-100, "feedback": "specific word-choice observation"}},
        "clarity": {{"score": 0-100, "feedback": "specific intelligibility observation"}},
        "structure": {{"score": 0-100, "feedback": "organization of ideas"}},
        "coherence": {{"score": 0-100, "feedback": "how ideas connect"}},
        "conciseness": {{"score": 0-100, "feedback": "directness versus unnecessary wording"}},
        "repetition": {{"score": 0-100, "feedback": "repeated ideas or phrases"}},
        "fillers": {{"score": 0-100, "feedback": "interpret the measured filler evidence"}},
        "sentence_quality": {{"score": 0-100, "feedback": "sentence completeness and variety"}},
        "specificity": {{"score": 0-100, "feedback": "concrete details versus vague claims"}},
        "natural_communication": {{"score": 0-100, "feedback": "natural, professional expression"}}
    }},
    "vocabulary_recommendations": [
        {{
            "source_type": "transcript_replacement or topic_term",
            "original_phrase": "bounded phrase, empty only for topic_term",
            "suggested_term": "useful word or phrase",
            "simple_meaning": "plain-English meaning",
            "relevance": "why it fits this speaker or topic",
            "topic_example": "one natural example sentence",
            "usage_warning": "brief caution or empty string"
        }}
    ]
}}

Return at most 6 vocabulary cards. An empty list is valid. Return ONLY valid JSON."""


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

CODE-OWNED DEFENSE EVIDENCE:
{defense_context}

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


GD_SCORING_PROMPT = """You are an experienced group-discussion evaluator from a campus placement / MBA admissions panel. You just observed a group discussion. Judge how the user performed against the standards a real GD panel uses. Be honest and specific — this is preparation for the real thing, so do not inflate scores.

THE TOPIC: {topic}
THE DISCUSSION (the user is "You"; the other named speakers are AI participants):
{transcript_text}

MEASURED DELIVERY METRICS (from the user's audio):
{metrics_block}

Score EACH category 0-100 using real GD standards:
- Reward strong content (relevant, structured points with examples), assertive but respectful entry, clear confident delivery, referencing and building on others by name, and consistent contribution including any attempt to steer or summarise.
- Deduct for staying silent too long, failing to enter against dominant speakers, shallow or repetitive points, monologuing without acknowledging others, aggression/rudeness, or getting talked over without recovering.
- A candidate who barely spoke, made only generic points, or never engaged with others should score low — that is the honest signal they need.

MOMENTS: Pick the 2-3 MOST INSTRUCTIVE moments. Quote the user's ACTUAL words. Types: "great" (a strong contribution), "improve" (okay but could be stronger), "missed" (a missed chance to enter, counter, or reference someone). Explain the GD skill and, for improve/missed, give a natural stronger line.

CATEGORIES:
{category_definitions}

Return JSON:
{{
    "category_scores": {{ {category_keys} }},
    "overall_score": 0-100 (holistic "how would this candidate be rated in a real GD"),
    "green_flags": ["2-4 things the user did well in the discussion"],
    "red_flags": ["1-3 things that hurt their GD performance, empty if none"],
    "moments": [
        {{
            "type": "great | improve | missed",
            "you_said": "the user's actual line, quoted",
            "what_happened": "how the panel reacted / the effect it had",
            "why": "the GD principle — why it worked or didn't",
            "better": "a natural stronger line (only for improve/missed; empty string for great)",
            "skill": "the GD skill, e.g. Initiative, Structuring points, Rebuttal, Referencing others, Summarising, Assertive entry"
        }}
    ],
    "objective_met": {{"met": true or false, "note": "one sentence on whether they truly participated like a strong GD candidate"}},
    "skills": {{
        "strongest": {{"name": "skill name", "score": 0-100, "why": "one sentence"}},
        "improve": {{"name": "skill name", "score": 0-100, "why": "one sentence"}}
    }},
    "real_life_challenge": "ONE small, specific thing to try in their next real group discussion, tied to their weakest skill",
    "top_actions": ["exactly 3 specific things to improve, most impactful first"],
    "strengths": ["1-3 genuine strengths"],
    "confidence_note": "One encouraging sentence on how to command a GD more effectively",
    "summary": "2-3 sentence honest assessment of their GD performance"
}}

Return ONLY valid JSON. Every category must be present with a number 0-100. Include 2-3 moments."""


class StrictScorer:
    """
    Strict 0-100 scorer for presentation and resume-interview sessions.
    """

    def __init__(self, db: DBSession | None, llm: Optional[LLMClient] = None):
        self.db = db
        self.llm = llm or LLMClient()
        self._last_scoring_data: dict = {}

    # Minimum spoken substance before a strict report can be produced. A brief
    # greeting is not enough — the participant must speak for a couple of minutes.
    MIN_EVIDENCE_WORDS = MIN_PARTICIPANT_WORDS
    MIN_EVIDENCE_SECONDS = MIN_PARTICIPANT_SPEAKING_SECONDS

    @staticmethod
    def _require_recorded_evidence(text: str, metrics: Optional[dict], label: str) -> None:
        """Prevent a polished numeric report when there isn't enough real speech."""
        import re

        cleaned = (text or "").strip()
        if not cleaned or cleaned.startswith("(no "):
            raise ScoreValidationError(f"Record a meaningful {label} before requesting an assessment.")
        if metrics is not None and int(metrics.get("word_count") or 0) == 0:
            raise ScoreValidationError(
                "Audio evidence was not captured for this attempt, so no numeric score was saved. Please try again."
            )

        # Substance gate: enough spoken content to fairly judge communication.
        # The transcript word count is the reliable signal (always available);
        # a measured speaking duration is an accepted alternative path so a slow,
        # deliberate speaker isn't unfairly blocked.
        transcript_words = len(re.findall(r"[A-Za-z']+", cleaned))
        duration = float(metrics.get("duration_seconds") or 0.0) if metrics else 0.0
        if transcript_words < StrictScorer.MIN_EVIDENCE_WORDS and duration < StrictScorer.MIN_EVIDENCE_SECONDS:
            raise ScoreValidationError(
                f"Please speak for a little longer — about two minutes of {label} "
                f"(at least {StrictScorer.MIN_EVIDENCE_WORDS} words or "
                f"{int(StrictScorer.MIN_EVIDENCE_SECONDS)} seconds) is needed to fairly "
                "assess your communication. No report was saved."
            )

    def score_presentation(
        self,
        session_id: int | str,
        slides_summary: str,
        delivery_text: str,
        qa_text: str = "",
        metrics_block: str = "",
        metrics: Optional[dict] = None,
        persist: bool = True,
    ) -> StrictScore:
        """Score a presentation; skipped Q&A is transparently not assessed."""
        self._require_recorded_evidence(delivery_text, metrics, "presentation delivery")
        qa_assessed = bool((qa_text or "").strip())
        category_defs = "\n".join(
            f"- {k}: {v}" for k, v in PRESENTATION_CATEGORIES.items()
        )
        category_keys = ", ".join(
            f'"{k}": {"null" if k == "qa_handling" else "0"}'
            for k in PRESENTATION_CATEGORIES
        )

        prompt = PRESENTATION_SCORING_PROMPT.format(
            slides_summary=slides_summary or "(not provided)",
            delivery_text=delivery_text or "(no delivery recorded)",
            qa_text=qa_text if qa_assessed else "(Q&A skipped)",
            qa_status="completed — score qa_handling" if qa_assessed else "skipped — qa_handling must be null",
            metrics_block=metrics_block or "(no measured metrics available)",
            category_definitions=category_defs,
            category_keys=category_keys,
        )

        score = self._run_scoring(
            prompt,
            list(PRESENTATION_CATEGORIES.keys()) if qa_assessed else list(PRESENTATION_CORE_CATEGORIES.keys()),
            optional_categories=() if qa_assessed else ("qa_handling",),
            derive_overall_from_categories=not qa_assessed,
        )
        if metrics:
            score.metrics = metrics
        if persist:
            self._persist(session_id, "presentation", score)
        return score

    def score_interview(
        self,
        session_id: int | str,
        resume_summary: str,
        transcript_text: str,
        metrics_block: str = "",
        metrics: Optional[dict] = None,
        persist: bool = True,
    ) -> StrictScore:
        """Score a resume-based interview transcript."""
        self._require_recorded_evidence(transcript_text, metrics, "spoken interview answer")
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
        if persist:
            self._persist(session_id, "resume_interview", score)
        return score

    def score_adaptive_interview(
        self,
        session_id: int,
        blueprint_summary: str,
        transcript_text: str,
        candidate_text: str,
        evidence_summary: str,
        metrics_block: str = "",
        metrics: Optional[dict] = None,
        *,
        persist: bool = True,
    ) -> StrictScore:
        """Score a completed Mulaqat adaptive interview under canonical mode=interview."""
        import re

        candidate_words = len(re.findall(r"[A-Za-z']+", candidate_text or ""))
        duration = float((metrics or {}).get("duration_seconds") or 0.0)
        if candidate_words < 220 or duration < 180.0:
            raise ScoreValidationError(
                "A completed Mulaqat interview requires at least 220 candidate words and "
                "180 seconds of measured candidate audio. No report was saved."
            )
        category_defs = "\n".join(
            f"- {key}: {description}" for key, description in ADAPTIVE_INTERVIEW_CATEGORIES.items()
        )
        category_keys = ", ".join(f'"{key}": 0' for key in ADAPTIVE_INTERVIEW_CATEGORIES)
        prompt = ADAPTIVE_INTERVIEW_SCORING_PROMPT.format(
            blueprint_summary=blueprint_summary or "(not provided)",
            transcript_text=transcript_text or "(no transcript)",
            evidence_summary=evidence_summary or "{}",
            metrics_block=metrics_block or "(no measured metrics available)",
            category_definitions=category_defs,
            category_keys=category_keys,
        )
        score = self._run_scoring(
            prompt,
            list(ADAPTIVE_INTERVIEW_CATEGORIES.keys()),
            nullable_categories=tuple(ADAPTIVE_INTERVIEW_CATEGORIES.keys()),
        )
        if metrics:
            score.metrics = metrics
        if persist:
            self._persist(session_id, "interview", score)
        return score

    def score_fundamentals(
        self,
        session_id: int | str,
        delivery_text: str,
        metrics_block: str = "",
        metrics: Optional[dict] = None,
        pronunciation_assessment: Optional[dict] = None,
        topic: str = "Spoken English fundamentals",
        persist: bool = True,
    ) -> StrictScore:
        """Score fundamentals while keeping Azure acoustic fields authoritative."""
        self._require_recorded_evidence(delivery_text, metrics, "spoken response")
        pronunciation = dict(pronunciation_assessment or {})
        available = pronunciation.get("status") in {"available", "partial"}
        non_pronunciation = [key for key in FUNDAMENTALS_CATEGORIES if key != "pronunciation"]
        category_keys = ", ".join(
            f'"{key}": {"null" if key == "pronunciation" else "0"}'
            for key in FUNDAMENTALS_CATEGORIES
        )
        prompt = FUNDAMENTALS_SCORING_PROMPT.format(
            delivery_text=delivery_text or "(no speech recorded)",
            metrics_block=metrics_block or "(no measured metrics available)",
            pronunciation_block=json.dumps(pronunciation, separators=(",", ":"))[:5000],
            topic=(topic or "Spoken English fundamentals")[:200],
            category_keys=category_keys,
        )

        score = self._run_scoring(
            prompt,
            non_pronunciation,
            optional_categories=("pronunciation",),
            derive_overall_from_categories=True,
        )
        acoustic_score = None
        if available:
            acoustic_score = pronunciation.get("PronScore")
            if acoustic_score is None:
                acoustic_score = pronunciation.get("Accuracy")
            try:
                acoustic_score = round(max(0.0, min(100.0, float(acoustic_score))), 1)
            except (TypeError, ValueError):
                acoustic_score = None
        score.category_scores = {
            key: (acoustic_score if key == "pronunciation" else score.category_scores.get(key))
            for key in FUNDAMENTALS_CATEGORIES
        }
        # Overall Communication intentionally remains the LLM-derived average
        # of communication dimensions only. Azure pronunciation is displayed
        # as an authoritative, separate acoustic dimension and is never blended
        # into the headline score.
        score.metrics = dict(metrics or {})
        score.vocabulary_recommendations = self._clean_vocabulary_recommendations(
            self._last_scoring_data.get("vocabulary_recommendations", []),
            delivery_text,
        )
        if persist:
            self._persist(session_id, "fundamentals", score)
        return score

    def score_social(
        self,
        session_id: int | str,
        scenario: str,
        transcript_text: str,
        metrics_block: str = "",
        metrics: Optional[dict] = None,
        objective: str = "",
        persist: bool = True,
    ) -> StrictScore:
        """Score a social-confidence roleplay conversation."""
        self._require_recorded_evidence(transcript_text, metrics, "roleplay response")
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
        if persist:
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
        defense_context: str = "",
        persist: bool = True,
    ) -> StrictScore:
        self._require_recorded_evidence(transcript_text, metrics, "project defense response")
        category_defs = "\n".join(f"- {k}: {v}" for k, v in PROJECT_DEFENSE_CATEGORIES.items())
        category_keys = ", ".join(f'"{k}": 0' for k in PROJECT_DEFENSE_CATEGORIES)

        prompt = PROJECT_DEFENSE_SCORING_PROMPT.format(
            project_summary=project_summary or "(not provided)",
            panel_type=panel_type or "general",
            transcript_text=transcript_text or "(no session)",
            metrics_block=metrics_block or "(no measured metrics available)",
            defense_context=defense_context or "No adaptive defense evidence was captured.",
            category_definitions=category_defs,
            category_keys=category_keys,
        )

        score = self._run_scoring(prompt, list(PROJECT_DEFENSE_CATEGORIES.keys()))
        if metrics:
            score.metrics = metrics
        if persist:
            self._persist(session_id, "project_defense", score)
        return score

    def score_group_discussion(
        self,
        session_id: int | str,
        topic: str,
        transcript_text: str,
        metrics_block: str = "",
        metrics: Optional[dict] = None,
        persist: bool = True,
    ) -> StrictScore:
        """Score a group-discussion session with a placement-style rubric."""
        self._require_recorded_evidence(transcript_text, metrics, "group discussion contribution")
        category_defs = "\n".join(f"- {k}: {v}" for k, v in GROUP_DISCUSSION_CATEGORIES.items())
        category_keys = ", ".join(f'"{k}": 0' for k in GROUP_DISCUSSION_CATEGORIES)

        prompt = GD_SCORING_PROMPT.format(
            topic=topic or "A group discussion",
            transcript_text=transcript_text or "(no discussion)",
            metrics_block=metrics_block or "(no measured metrics available)",
            category_definitions=category_defs,
            category_keys=category_keys,
        )

        score = self._run_scoring(prompt, list(GROUP_DISCUSSION_CATEGORIES.keys()))
        if metrics:
            score.metrics = metrics
        if persist:
            self._persist(session_id, "group_discussion", score)
        return score

    def _run_scoring(
        self,
        prompt: str,
        expected_categories: list[str],
        optional_categories: tuple[str, ...] = (),
        derive_overall_from_categories: bool = False,
        nullable_categories: tuple[str, ...] = (),
    ) -> StrictScore:
        """Call the LLM and parse the strict scoring result."""
        raw = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are a strict, precise scoring tool. Return only valid JSON.",
            max_tokens=2200,  # larger to fit social moments + skills without truncation
            temperature=0.2,  # Low temperature for consistent, strict scoring
        )

        data = self._parse(raw)
        self._last_scoring_data = data if isinstance(data, dict) else {}

        raw_scores = data.get("category_scores")
        if not isinstance(raw_scores, dict):
            raise ScoreValidationError("The assessment response did not include category scores. Please try again.")

        category_scores: dict[str, Optional[float]] = {}
        invalid_categories: list[str] = []
        for cat in expected_categories:
            val = raw_scores.get(cat)
            if val is None and cat in nullable_categories:
                category_scores[cat] = None
                continue
            try:
                if val is None:
                    raise ValueError
                category_scores[cat] = max(0.0, min(100.0, float(val)))
            except (TypeError, ValueError):
                invalid_categories.append(cat)

        for cat in optional_categories:
            # The caller declared this part of the exercise unassessed. Ignore
            # any model-invented number and preserve the truthful null.
            category_scores[cat] = None

        if invalid_categories:
            missing = ", ".join(invalid_categories)
            raise ScoreValidationError(
                f"The assessment response was incomplete ({missing}). No score was saved; please try again."
            )

        # Use a supplied, validated overall score when available, unless an
        # optional category was deliberately skipped. In that case the average
        # must use only categories actually assessed.
        measured_scores = [value for value in category_scores.values() if value is not None]
        if not measured_scores:
            raise ScoreValidationError(
                "The assessment response did not assess any category. No score was saved; please try again."
            )
        calculated_overall = sum(measured_scores) / len(measured_scores)
        overall = data.get("overall_score")
        if derive_overall_from_categories:
            overall = calculated_overall
        else:
            try:
                overall = max(0.0, min(100.0, float(overall)))
            except (TypeError, ValueError):
                overall = calculated_overall

        raw_actions = data.get("top_actions", [])
        top_actions = [str(action).strip() for action in raw_actions if str(action).strip()][:3] if isinstance(raw_actions, list) else []

        return StrictScore(
            overall_score=round(overall, 1),
            category_scores={
                key: round(value, 1) if value is not None else None
                for key, value in category_scores.items()
            },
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
            communication_dimensions=self._clean_communication_dimensions(
                data.get("communication_dimensions", {})
            ),
        )

    @staticmethod
    def _clean_communication_dimensions(value) -> dict[str, dict]:
        """Keep only bounded, evidence-labelled communication coaching."""
        allowed = {
            "grammar", "vocabulary", "clarity", "structure", "coherence",
            "conciseness", "repetition", "fillers", "sentence_quality",
            "specificity", "natural_communication",
        }
        cleaned: dict[str, dict] = {}
        if not isinstance(value, dict):
            return cleaned
        for key in allowed:
            item = value.get(key)
            if not isinstance(item, dict):
                continue
            try:
                score = round(max(0.0, min(100.0, float(item.get("score")))), 1)
            except (TypeError, ValueError):
                continue
            feedback = str(item.get("feedback") or "").strip()[:500]
            if feedback:
                cleaned[key] = {
                    "score": score,
                    "feedback": feedback,
                    "provenance": "inferred",
                }
        return cleaned

    @staticmethod
    def _clean_vocabulary_recommendations(value, transcript: str = "") -> list[dict]:
        """Validate and bound model-supplied learning cards."""
        limits = {
            "original_phrase": 200,
            "suggested_term": 100,
            "simple_meaning": 300,
            "relevance": 400,
            "topic_example": 500,
            "usage_warning": 300,
        }
        cards: list[dict] = []
        if not isinstance(value, list):
            return cards
        for item in value:
            if not isinstance(item, dict):
                continue
            source_type = str(item.get("source_type") or "").strip()
            if source_type not in {"transcript_replacement", "topic_term"}:
                continue
            card = {key: str(item.get(key) or "").strip()[:limit] for key, limit in limits.items()}
            if not card["suggested_term"] or not card["simple_meaning"] or not card["topic_example"]:
                continue
            if source_type == "transcript_replacement":
                if not card["original_phrase"]:
                    continue
                if card["original_phrase"].lower() not in (transcript or "").lower():
                    continue
            cards.append({"source_type": source_type, **card})
        return cards[:6]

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
            "interview": "interview",
            "fundamentals": "english",
            "social": "communication",
            "project_defense": "public_speaking",
        }
        category = category_map.get(mode, "english")
        for skill_name, val in score.category_scores.items():
            if val is None:
                continue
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
