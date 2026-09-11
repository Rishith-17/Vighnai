"""
Project Presentation & Defense Engine.

Flow:
1. start(project_info, panel_type, intensity)
   - Stores the project details + picks a panel persona; returns an opening.
2. add_presentation(user_text, audio)
   - Silently accumulates the user's spoken presentation of the project.
3. begin_grill()
   - Generates tough, ADVERSARIAL questions tailored to the project + panel
     type (probing weak points — "analyze like hacking" / red-team style).
4. answer(user_text, audio)
   - Records the answer, then asks a sharper follow-up (drilling into weak
     spots) or moves to the next question.
5. finish()
   - Strict scoring + a "poke holes" list of the project's weakest points.

Panel types: investor, technical, academic, hackathon.
Intensity 1-5 controls how brutal the grilling is.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session as DBSession

from app.llm_client import LLMClient
from app.repositories import SessionRepository
from app.engines.strict_scorer import StrictScorer, StrictScore
from app.speech_analysis import analyze_audio, SpeechMetrics, _pace_verdict


PANEL_TYPES = {
    "investor": "an investor panel focused on market size, business model, revenue, competition, and whether this can scale into a real business",
    "technical": "a senior technical review panel focused on architecture, design trade-offs, scalability, edge cases, security, and correctness",
    "academic": "an academic thesis-defense committee focused on methodology, rigor, novelty, evidence, and limitations",
    "hackathon": "a hackathon judging panel focused on innovation, the live demo, real-world impact, and what was actually built vs. claimed",
}


GRILL_GENERATION_PROMPT = """You are {panel_desc}. A presenter just described and presented their project. Generate TOUGH, ADVERSARIAL questions that probe the WEAKEST points — like a red-team stress-test designed to expose gaps in their understanding.

PROJECT:
{project_summary}

WHAT THE PRESENTER SAID DURING THE PRESENTATION:
{presentation_text}

INTENSITY: {intensity}/5 (higher = more brutal, skeptical, and probing).

Generate {num_questions} sharp questions that:
- Attack the weakest / least-defended parts of the project.
- Challenge their design/approach choices ("Why X and not Y?").
- Test whether they truly understand it (no hand-waving allowed).
- Fit the panel's focus.

Return JSON: {{ "questions": ["q1", "q2", "q3"] }}
Return ONLY valid JSON."""


FOLLOWUP_PROMPT = """You are {panel_desc} grilling a presenter about their project (intensity {intensity}/5).

The question was: "{question}"
Their answer was: "{answer}"

If their answer was weak, vague, or dodged the point, ask ONE sharper follow-up that drills into that weakness. If it was solid, briefly acknowledge and move on with the next probing question. Keep it to 1-2 sentences, in character as the panel.

Return ONLY the next question/line to say (plain text, no JSON)."""


class ProjectDefenseEngine:
    """Manages project presentation + adversarial defense with strict scoring."""

    def __init__(self, db: DBSession, llm: Optional[LLMClient] = None):
        self.db = db
        self.llm = llm or LLMClient()

        self._session_id: Optional[int] = None
        self._project: dict = {}
        self._panel_type: str = "technical"
        self._intensity: int = 3
        self._presentation_parts: list[str] = []
        self._questions: list[str] = []
        self._q_index: int = 0
        self._qa: list[dict] = []
        self._transcript: list[dict] = []
        self._agg = SpeechMetrics()

    @property
    def session_id(self) -> Optional[int]:
        return self._session_id

    def start(self, project_info: dict, panel_type: str = "technical", intensity: int = 3) -> dict:
        """Begin a project-defense session from the project form."""
        self._project = project_info or {}
        self._panel_type = panel_type if panel_type in PANEL_TYPES else "technical"
        self._intensity = max(1, min(5, int(intensity)))

        title = self._project.get("title") or "your project"
        session = SessionRepository.create(
            self.db,
            session_type="project_defense",
            topic=f"Project defense: {title}",
            difficulty_level=self._intensity,
        )
        self._session_id = session.id

        opening = (
            f"Welcome. We're here to review {title}. "
            f"Please walk us through your project — the problem, your solution, and how it works. "
            f"When you're done, we'll have some questions."
        )
        self._transcript.append({
            "role": "assistant", "text": opening, "phase": "intro",
            "timestamp": datetime.utcnow().isoformat(),
        })

        return {
            "session_id": self._session_id,
            "panel_type": self._panel_type,
            "intensity": self._intensity,
            "opening_message": opening,
            "project_title": title,
        }

    def add_presentation(self, user_text: str, audio_bytes: Optional[bytes] = None, src_ext: str = "webm") -> dict:
        """Silently record a chunk of the spoken presentation."""
        text = (user_text or "").strip()
        if text:
            self._presentation_parts.append(text)
            self._transcript.append({
                "role": "user", "text": text, "phase": "presentation",
                "timestamp": datetime.utcnow().isoformat(),
            })
        self._accumulate_metrics(text, audio_bytes, src_ext)
        return {
            "recorded": bool(text),
            "presentation_word_count": sum(len(p.split()) for p in self._presentation_parts),
        }

    def begin_grill(self, num_questions: int = 4) -> dict:
        """Generate adversarial questions and return the first."""
        prompt = GRILL_GENERATION_PROMPT.format(
            panel_desc=PANEL_TYPES[self._panel_type],
            project_summary=self._project_summary(),
            presentation_text=self._presentation_text() or "(no presentation captured)",
            intensity=self._intensity,
            num_questions=num_questions,
        )
        raw = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are a tough evaluation panel. Return only valid JSON.",
            max_tokens=640,
            temperature=0.6,
        )
        data = self._parse(raw)
        questions = [q for q in data.get("questions", []) if q][:num_questions]
        if not questions:
            questions = ["What is the single biggest weakness of your project, and how would you address it?"]

        self._questions = questions
        self._q_index = 0
        first = self._questions[0]
        self._transcript.append({
            "role": "assistant", "text": first, "phase": "grill_q",
            "timestamp": datetime.utcnow().isoformat(),
        })
        return {
            "phase": "grill",
            "question": first,
            "question_index": 0,
            "total_questions": len(self._questions),
        }

    def answer(self, user_text: str, audio_bytes: Optional[bytes] = None, src_ext: str = "webm") -> dict:
        """Record an answer; return a sharper follow-up or the next question."""
        answer_text = (user_text or "").strip()
        current_q = self._questions[self._q_index] if self._q_index < len(self._questions) else ""
        self._qa.append({"question": current_q, "answer": answer_text})
        self._transcript.append({
            "role": "user", "text": answer_text, "phase": "grill_a",
            "timestamp": datetime.utcnow().isoformat(),
        })
        self._accumulate_metrics(answer_text, audio_bytes, src_ext)

        # Generate an adaptive follow-up / next question via the panel.
        followup = self.llm.single_prompt(
            prompt=FOLLOWUP_PROMPT.format(
                panel_desc=PANEL_TYPES[self._panel_type],
                intensity=self._intensity,
                question=current_q,
                answer=answer_text or "(no answer)",
            ),
            system_prompt="You are a tough evaluation panel. Return only the next line to say.",
            max_tokens=160,
            temperature=0.6,
        ).strip()

        self._q_index += 1
        done = self._q_index >= len(self._questions)

        self._transcript.append({
            "role": "assistant", "text": followup, "phase": "grill_q",
            "timestamp": datetime.utcnow().isoformat(),
        })

        return {
            "phase": "grill",
            "question": followup,
            "question_index": self._q_index,
            "total_questions": len(self._questions),
            "grill_complete": done,
        }

    def finish(self) -> dict:
        """Score the presentation + defense and finalize."""
        if self._session_id:
            SessionRepository.complete(self.db, self._session_id, self._transcript)

        self._finalize_metrics()

        scorer = StrictScorer(self.db, self.llm)
        score: StrictScore = scorer.score_project_defense(
            session_id=self._session_id,
            project_summary=self._project_summary(),
            panel_type=self._panel_type,
            transcript_text=self._transcript_text(),
            metrics_block=self._agg.summary_for_prompt(),
            metrics=self._agg.to_dict(),
        )

        return {
            "session_id": self._session_id,
            "mode": "project_defense",
            "overall_score": score.overall_score,
            "category_scores": score.category_scores,
            "top_actions": score.top_actions,
            "strengths": score.strengths,
            "poke_holes": score.poke_holes,
            "confidence_note": score.confidence_note,
            "summary": score.summary,
            "metrics": score.metrics,
        }

    # ── Internals ──

    def _project_summary(self) -> str:
        p = self._project
        parts = []
        for label, key in [
            ("Title", "title"), ("Problem", "problem"), ("Solution", "solution"),
            ("Tech/Stack", "tech"), ("Your role", "role"), ("Results", "results"),
            ("Notes", "notes"),
        ]:
            val = (p.get(key) or "").strip()
            if val:
                parts.append(f"{label}: {val}")
        return "\n".join(parts) or "(no project details provided)"

    def _presentation_text(self) -> str:
        return "\n".join(self._presentation_parts)

    def _accumulate_metrics(self, text: str, audio_bytes: Optional[bytes], src_ext: str) -> None:
        seg = analyze_audio(audio_bytes or b"", text, src_ext=src_ext)
        self._agg.duration_seconds += seg.duration_seconds
        self._agg.word_count += seg.word_count
        self._agg.filler_count += seg.filler_count
        self._agg.stumble_count += seg.stumble_count
        self._agg.long_pause_count += seg.long_pause_count
        self._agg.total_pause_seconds += seg.total_pause_seconds
        self._agg.filler_words_found = sorted(
            set(self._agg.filler_words_found) | set(seg.filler_words_found)
        )

    def _finalize_metrics(self) -> None:
        dur = self._agg.duration_seconds
        if dur >= 1.0 and self._agg.word_count > 0:
            self._agg.words_per_minute = round(self._agg.word_count / (dur / 60.0), 1)
            self._agg.filler_rate_per_min = round(self._agg.filler_count / (dur / 60.0), 1)
        elif self._agg.word_count > 0 and self._agg.words_per_minute == 0:
            self._agg.words_per_minute = 140.0
        self._agg.pace_verdict = _pace_verdict(self._agg.words_per_minute)

    def _transcript_text(self) -> str:
        lines = []
        for e in self._transcript:
            phase = e.get("phase", "")
            if e.get("role") == "user":
                label = "PRESENTER" if phase == "presentation" else "PRESENTER (answer)"
            else:
                label = "PANEL"
            lines.append(f"{label}: {e.get('text','')}")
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
            s, e = text.find("{"), text.rfind("}") + 1
            if s >= 0 and e > s:
                try:
                    return json.loads(text[s:e])
                except json.JSONDecodeError:
                    pass
        return {}


def list_panel_types() -> list[dict]:
    return [
        {"key": "investor", "title": "Investor Pitch", "focus": "Market, business model, scale"},
        {"key": "technical", "title": "Technical Review", "focus": "Architecture, trade-offs, security"},
        {"key": "academic", "title": "Academic Defense", "focus": "Methodology, rigor, novelty"},
        {"key": "hackathon", "title": "Hackathon Judge", "focus": "Innovation, demo, impact"},
    ]
