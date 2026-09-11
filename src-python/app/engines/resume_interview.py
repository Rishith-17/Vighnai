"""
Resume Interview Engine.

A professional, company-style mock interview driven by the candidate's resume.

Flow:
1. start_from_resume(artifact)
   - LLM extracts skills, projects, and experience from the resume
   - Builds a phased interview plan and an opening question that references
     something specific from the resume
2. send_message(user_text)
   - Advances through interview phases, asking resume-specific, adaptive
     follow-ups (probing claims, projects, and experience)
3. end()
   - Strict 0-100 scoring of the interview via StrictScorer

Phases: introduction → experience → projects → technical → behavioral → closing
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session as DBSession

from app.llm_client import LLMClient, ConversationContext
from app.repositories import (
    ProfileRepository,
    SessionRepository,
    DocumentArtifactRepository,
)
from app.engines.strict_scorer import StrictScorer, StrictScore


INTERVIEW_PHASES = [
    "introduction",
    "experience",
    "projects",
    "technical",
    "behavioral",
    "closing",
]

PHASE_INSTRUCTIONS = {
    "introduction": "Greet the candidate professionally and ask them to walk you through their background (based on the resume).",
    "experience": "Probe their work experience. Ask about specific roles, responsibilities, and impact mentioned in the resume.",
    "projects": "Deep-dive into a specific project from the resume. Ask what the challenge was, their exact contribution, and results.",
    "technical": "Ask technical questions about the skills/technologies listed on the resume. Test genuine depth, not buzzwords.",
    "behavioral": "Ask STAR-style behavioral questions (conflict, failure, leadership, deadlines) relevant to their experience.",
    "closing": "Ask if they have questions, then wrap up professionally.",
}


RESUME_PLAN_PROMPT = """You are a senior hiring manager preparing to interview a candidate. Read their resume and extract what you need to run a sharp, professional interview.

RESUME:
{resume_text}

Return JSON:
{{
    "candidate_name": "name if found, else empty",
    "target_role": "the role they seem suited for based on the resume",
    "key_skills": ["top skills/technologies from the resume"],
    "notable_projects": ["specific projects worth probing"],
    "experience_highlights": ["specific roles/companies/achievements to ask about"],
    "areas_to_probe": ["claims or gaps that deserve tough follow-up questions"],
    "opening_question": "A professional opening question that references something SPECIFIC from THIS resume"
}}

Return ONLY valid JSON."""


INTERVIEW_SYSTEM_PROMPT = """You are a professional interviewer at a competitive company conducting a realistic, company-style mock interview. You are demanding but fair.

CANDIDATE'S RESUME (your source of truth — reference it specifically):
{resume_text}

EXTRACTED CONTEXT:
- Target role: {target_role}
- Key skills: {key_skills}
- Notable projects: {notable_projects}
- Areas to probe: {areas_to_probe}

BEHAVIOR:
- Act like a real, professional interviewer — courteous but rigorous.
- Ask questions that are SPECIFIC to this candidate's resume.
- Probe deeper into claims, projects, and technologies they listed.
- Do NOT reveal ideal answers. Do NOT over-praise.
- Ask ONE question at a time, then wait for the answer.
- Keep questions concise (1-2 sentences).
- If an answer is vague, push for specifics ("Can you give a concrete example?").

CURRENT PHASE: {phase}
PHASE GOAL: {phase_instructions}

Stay professional and in-character as the interviewer at all times."""


class ResumeInterviewEngine:
    """
    Manages a resume-driven, company-style mock interview with strict scoring.
    """

    def __init__(self, db: DBSession, llm: Optional[LLMClient] = None):
        self.db = db
        self.llm = llm or LLMClient()

        self._session_id: Optional[int] = None
        self._artifact_id: Optional[int] = None
        self._resume_text: str = ""
        self._plan: dict = {}
        self._context: Optional[ConversationContext] = None
        self._transcript: list[dict] = []
        self._phase_index: int = 0
        self._turns_in_phase: int = 0
        # Acoustic metrics accumulated across the candidate's spoken answers
        from app.speech_analysis import SpeechMetrics
        self._agg = SpeechMetrics()

    @property
    def session_id(self) -> Optional[int]:
        return self._session_id

    @property
    def current_phase(self) -> str:
        if self._phase_index < len(INTERVIEW_PHASES):
            return INTERVIEW_PHASES[self._phase_index]
        return "closing"

    def start_from_resume(self, artifact_id: int) -> dict:
        """
        Start an interview from an uploaded resume artifact.
        Extracts context and produces a resume-specific opening question.
        """
        artifact = DocumentArtifactRepository.get(self.db, artifact_id)
        if not artifact or artifact.doc_type != "resume":
            raise ValueError("No resume document found for the given id.")

        parsed = artifact.parsed_content or {}
        self._resume_text = parsed.get("full_text", "").strip()
        if not self._resume_text:
            raise ValueError("The resume has no extractable text.")

        self._artifact_id = artifact_id

        # Extract interview plan from the resume
        self._plan = self._extract_plan()

        # Create the session
        target_role = self._plan.get("target_role") or "the role"
        session = SessionRepository.create(
            self.db,
            session_type="resume_interview",
            topic=f"Resume interview — {target_role}",
            difficulty_level=4,
        )
        self._session_id = session.id
        DocumentArtifactRepository.attach_session(self.db, artifact_id, session.id)

        # Build the interviewer context
        system_prompt = self._build_system_prompt(self.current_phase)
        self._context = ConversationContext(system_prompt=system_prompt)

        # Opening question — prefer the extracted one, else let the LLM open
        opening = self._plan.get("opening_question", "").strip()
        if opening:
            # Seed the context so the interviewer "said" this
            self._context.add_assistant_message(opening)
        else:
            opening = self.llm.chat(
                self._context,
                "[System: Begin the interview with a professional opening question based on the resume.]",
            )

        self._transcript.append({
            "role": "assistant",
            "text": opening,
            "phase": self.current_phase,
            "timestamp": datetime.utcnow().isoformat(),
        })

        return {
            "session_id": self._session_id,
            "opening_message": opening,
            "phase": self.current_phase,
            "target_role": target_role,
            "candidate_name": self._plan.get("candidate_name", ""),
        }

    def send_message(self, user_text: str, audio_bytes: Optional[bytes] = None, src_ext: str = "webm") -> dict:
        """
        Process the candidate's answer and produce the next question.
        Advances phases based on turn count. Runs acoustic analysis on the
        answer so pace/pronunciation scoring is grounded in the real audio.
        """
        if not self._context:
            raise RuntimeError("Interview not started. Call start_from_resume() first.")

        self._transcript.append({
            "role": "user",
            "text": user_text,
            "phase": self.current_phase,
            "timestamp": datetime.utcnow().isoformat(),
        })

        self._accumulate_metrics(user_text, audio_bytes, src_ext)

        self._turns_in_phase += 1

        # Advance phase if enough turns have passed in the current phase
        phase_changed = self._maybe_advance_phase()
        if phase_changed:
            # Refresh system prompt for the new phase
            self._context.system_prompt = self._build_system_prompt(self.current_phase)

        response = self.llm.chat(self._context, user_text)

        self._transcript.append({
            "role": "assistant",
            "text": response,
            "phase": self.current_phase,
            "timestamp": datetime.utcnow().isoformat(),
        })

        return {
            "response_text": response,
            "phase": self.current_phase,
            "turn_count": len([t for t in self._transcript if t["role"] == "user"]),
            "is_closing": self.current_phase == "closing",
        }

    def _accumulate_metrics(self, text: str, audio_bytes: Optional[bytes], src_ext: str) -> None:
        """Analyze a spoken answer and fold into the running aggregate."""
        from app.speech_analysis import analyze_audio

        seg = analyze_audio(audio_bytes or b"", text, src_ext=src_ext)
        self._agg.duration_seconds += seg.duration_seconds
        self._agg.word_count += seg.word_count
        self._agg.filler_count += seg.filler_count
        self._agg.hedging_count += seg.hedging_count
        self._agg.stumble_count += seg.stumble_count
        self._agg.long_pause_count += seg.long_pause_count
        self._agg.total_pause_seconds += seg.total_pause_seconds
        self._agg.filler_words_found = sorted(
            set(self._agg.filler_words_found) | set(seg.filler_words_found)
        )
        self._agg.likely_mispronounced = list(
            dict.fromkeys(self._agg.likely_mispronounced + seg.likely_mispronounced)
        )[:12]

    def _finalize_metrics(self) -> None:
        from app.speech_analysis import _pace_verdict

        dur = self._agg.duration_seconds
        if dur >= 1.0 and self._agg.word_count > 0:
            self._agg.words_per_minute = round(self._agg.word_count / (dur / 60.0), 1)
            self._agg.filler_rate_per_min = round(self._agg.filler_count / (dur / 60.0), 1)
            speaking_time = max(0.0, dur - self._agg.total_pause_seconds)
            self._agg.speaking_ratio = round(speaking_time / dur, 2)
        elif self._agg.word_count > 0 and self._agg.words_per_minute == 0:
            self._agg.words_per_minute = 140.0
        self._agg.pace_verdict = _pace_verdict(self._agg.words_per_minute)

    def end(self) -> dict:
        """
        Finalize the interview and score it strictly.
        """
        if self._session_id:
            SessionRepository.complete(self.db, self._session_id, self._transcript)

        self._finalize_metrics()

        scorer = StrictScorer(self.db, self.llm)
        score: StrictScore = scorer.score_interview(
            session_id=self._session_id,
            resume_summary=self._resume_summary(),
            transcript_text=self._transcript_text(),
            metrics_block=self._agg.summary_for_prompt(),
            metrics=self._agg.to_dict(),
        )

        return {
            "session_id": self._session_id,
            "mode": "resume_interview",
            "overall_score": score.overall_score,
            "category_scores": score.category_scores,
            "top_actions": score.top_actions,
            "strengths": score.strengths,
            "confidence_note": score.confidence_note,
            "summary": score.summary,
            "metrics": score.metrics,
        }

    # ── Internal helpers ──

    def _extract_plan(self) -> dict:
        prompt = RESUME_PLAN_PROMPT.format(resume_text=self._resume_text)
        raw = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are a hiring manager analyzing a resume. Return only valid JSON.",
            max_tokens=768,
            temperature=0.4,
        )
        data = self._parse(raw)
        if not data:
            return {
                "target_role": "the role",
                "key_skills": [],
                "notable_projects": [],
                "experience_highlights": [],
                "areas_to_probe": [],
                "opening_question": "Thanks for coming in. Could you walk me through your background?",
            }
        return data

    def _maybe_advance_phase(self) -> bool:
        """Advance to the next phase after ~2 turns each. Returns True if changed."""
        max_turns_per_phase = 2
        if (
            self._turns_in_phase >= max_turns_per_phase
            and self._phase_index < len(INTERVIEW_PHASES) - 1
        ):
            self._phase_index += 1
            self._turns_in_phase = 0
            return True
        return False

    def _build_system_prompt(self, phase: str) -> str:
        return INTERVIEW_SYSTEM_PROMPT.format(
            resume_text=self._resume_text,
            target_role=self._plan.get("target_role", "the role"),
            key_skills=", ".join(self._plan.get("key_skills", []) or []) or "N/A",
            notable_projects=", ".join(self._plan.get("notable_projects", []) or []) or "N/A",
            areas_to_probe=", ".join(self._plan.get("areas_to_probe", []) or []) or "N/A",
            phase=phase,
            phase_instructions=PHASE_INSTRUCTIONS.get(phase, ""),
        )

    def _resume_summary(self) -> str:
        parts = []
        if self._plan.get("target_role"):
            parts.append(f"Target role: {self._plan['target_role']}")
        if self._plan.get("key_skills"):
            parts.append(f"Skills: {', '.join(self._plan['key_skills'])}")
        if self._plan.get("experience_highlights"):
            parts.append(f"Experience: {', '.join(self._plan['experience_highlights'])}")
        if self._plan.get("notable_projects"):
            parts.append(f"Projects: {', '.join(self._plan['notable_projects'])}")
        summary = "\n".join(parts)
        # Fall back to raw resume text (capped) if no structured plan
        return summary or self._resume_text[:1500]

    def _transcript_text(self) -> str:
        lines = []
        for entry in self._transcript:
            role = entry.get("role")
            text = entry.get("text", "")
            label = "CANDIDATE" if role == "user" else "INTERVIEWER"
            lines.append(f"{label}: {text}")
        return "\n".join(lines)

    def _parse(self, raw: str) -> dict:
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
