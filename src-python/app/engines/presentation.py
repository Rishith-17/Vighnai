"""
Presentation Engine.

Flow:
1. start_from_document(artifact, mode, slide_index)
   - AI analyzes the slides and produces a short plan + tips
   - Determines which slides are in scope (one slide or the full deck)
   - Returns the plan, the slide list, and a "you're on" prompt
2. add_delivery(user_text)
   - Silently accumulates the presenter's spoken delivery (AI does NOT interrupt)
3. begin_qa()
   - Generates 2-3 audience questions grounded in the slide content
4. answer_qa(user_text)
   - Records the presenter's answer to the current question, advances to next
5. finish()
   - Strict 0-100 scoring of delivery + Q&A via StrictScorer

The AI is a SILENT JUDGE during delivery (per the design), then an audience
during Q&A. Scoring is handled by the shared StrictScorer.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Optional

from sqlalchemy.orm import Session as DBSession

from app.llm_client import LLMClient
from app.repositories import (
    SessionRepository,
    DocumentArtifactRepository,
    require_report_eligibility,
)
from app.engines.strict_scorer import StrictScorer, StrictScore


PLAN_PROMPT = """You are a presentation coach preparing a presenter to deliver these slides.

SLIDES (in scope for this delivery):
{slides_summary}

Produce a short, practical plan to help them deliver well. Return JSON:
{{
    "focus_points": ["3-4 things to focus on while presenting these slides"],
    "opening_tip": "One tip for a strong opening",
    "estimated_minutes": 2,
    "encouragement": "One short encouraging sentence"
}}

Return ONLY valid JSON."""


QA_GENERATION_PROMPT = """You are an audience member at a presentation. Based on the slides below, generate challenging but fair audience questions.

SLIDES:
{slides_summary}

PRESENTER'S DELIVERY (what they said):
{delivery_text}

Generate {num_questions} audience questions that:
- Probe the content of the presentation
- Test whether the presenter truly understands their material
- Are realistic questions a curious/skeptical audience would ask

Return JSON:
{{
    "questions": ["question 1", "question 2", "question 3"]
}}

Return ONLY valid JSON."""


class PresentationEngine:
    """
    Manages a presentation practice session: plan → silent delivery → Q&A → score.
    """

    MINIMUM_TURNS = 1

    def __init__(self, db: DBSession | Any, llm: Optional[LLMClient] = None):
        # A raw SQLAlchemy session is accepted for local development and tests;
        # production routes inject owner-scoped dialogue persistence.
        self.persistence = None if isinstance(db, DBSession) else db
        self.db: DBSession | None = db if isinstance(db, DBSession) else getattr(db, "scorer_db", None)
        self.llm = llm or LLMClient()

        self._topic: str = ""
        self._session_id: Optional[int | str] = None
        self._artifact_id: Optional[int | str] = None
        self._slides: list[dict] = []          # slides in scope
        self._all_slides: list[dict] = []       # full deck (for reference)
        self._mode: str = "full"                 # "slide" or "full"
        self._delivery_parts: list[str] = []     # accumulated spoken delivery
        self._qa_questions: list[str] = []
        self._qa_answers: list[dict] = []        # {question, answer}
        self._qa_index: int = 0
        self._transcript: list[dict] = []
        # Acoustic metrics accumulated across delivery segments
        from app.speech_analysis import SpeechMetrics
        self._agg = SpeechMetrics()

    @property
    def session_id(self) -> Optional[int]:
        return self._session_id

    def start_from_document(
        self,
        artifact_id: int | str,
        mode: str = "full",
        slide_indices: Optional[list[int]] = None,
        slide_index: Optional[int] = None,
        artifact: Optional[dict] = None,
    ) -> dict:
        """Start a presentation session scoped to the whole deck or selected slides.

        ``slide_indices`` contains the 1-based slide numbers chosen in the UI.
        The selected scope is used consistently for the plan, Q&A, and scoring.
        The caller supplies ``artifact`` when documents are owner-scoped, so this
        engine never reads another owner's deck.
        """
        if artifact is None:
            row = DocumentArtifactRepository.get(self.db, int(artifact_id))
            if not row or row.doc_type != "presentation":
                raise ValueError("No presentation document found for the given id.")
            artifact = {"parsed_content": row.parsed_content or {}}
        parsed = dict(artifact.get("parsed_content") or {})
        self._all_slides = parsed.get("slides", [])
        if not self._all_slides:
            raise ValueError("The presentation has no slides.")

        self._mode = mode
        self._artifact_id = artifact_id

        # Determine slides in scope. A custom selection can contain one or many
        # slides, but is always ordered by the original deck order.
        if mode in {"slides", "slide"}:
            requested = sorted(set(slide_indices or ([slide_index] if slide_index is not None else [])))
            if not requested:
                raise ValueError("Select at least one slide to begin rehearsal.")
            available = {slide.get("index") for slide in self._all_slides}
            missing = [index for index in requested if index not in available]
            if missing:
                raise ValueError(f"Slide {missing[0]} not found.")
            self._slides = [slide for slide in self._all_slides if slide.get("index") in requested]
            label = "slide" if len(requested) == 1 else "slides"
            topic = f"Presentation: {parsed.get('filename', 'deck')} — {label} {', '.join(map(str, requested))}"
        elif mode == "full":
            self._slides = self._all_slides
            topic = f"Presentation: {parsed.get('filename', 'deck')} — full deck"
        else:
            raise ValueError("mode must be 'full' or 'slides'.")

        self._topic = topic
        # Generate a short delivery plan before the session exists so a failed
        # plan never leaves an empty session behind.
        plan = self._generate_plan()
        self._plan = plan

        if self.persistence is not None:
            self._session_id = self.persistence.create(
                title=topic, difficulty=3, state=self.snapshot()
            )
        else:
            session = SessionRepository.create(
                self.db, session_type="presentation", topic=topic, difficulty_level=3
            )
            self._session_id = session.id
            DocumentArtifactRepository.attach_session(self.db, int(artifact_id), session.id)

        return {
            "session_id": self._session_id,
            "mode": self._mode,
            "slides_in_scope": self._slides,
            "total_slides": len(self._all_slides),
            "plan": plan,
        }

    def snapshot(self) -> dict:
        """Return the durable state needed to resume this rehearsal elsewhere."""
        return {
            "schema_version": 1,
            "mode_kind": "presentation",
            "topic": self._topic,
            "artifact_id": self._artifact_id,
            "presentation_mode": self._mode,
            "slides": self._slides,
            "all_slides": self._all_slides,
            "plan": getattr(self, "_plan", {}),
            "delivery_parts": self._delivery_parts,
            "qa_questions": self._qa_questions,
            "qa_answers": self._qa_answers,
            "qa_index": self._qa_index,
            "metrics": self._agg.to_dict(),
            "transcript": list(self._transcript),
        }

    @classmethod
    def rehydrate(cls, persistence: Any, session_id: str | int, llm: Optional[LLMClient] = None) -> "PresentationEngine":
        """Rebuild a presentation rehearsal from durable owner-scoped state."""
        from app.speech_analysis import SpeechMetrics

        snapshot = persistence.load(session_id)
        state = snapshot.state
        engine = cls(persistence, llm=llm)
        engine._session_id = snapshot.session_id
        engine._topic = str(state.get("topic") or "")
        engine._artifact_id = state.get("artifact_id")
        engine._mode = str(state.get("presentation_mode") or "full")
        engine._slides = [dict(item) for item in state.get("slides") or []]
        engine._all_slides = [dict(item) for item in state.get("all_slides") or []]
        engine._plan = dict(state.get("plan") or {})
        engine._delivery_parts = [str(item) for item in state.get("delivery_parts") or []]
        engine._qa_questions = [str(item) for item in state.get("qa_questions") or []]
        engine._qa_answers = [dict(item) for item in state.get("qa_answers") or []]
        engine._qa_index = int(state.get("qa_index") or 0)
        engine._transcript = [dict(entry) for entry in snapshot.transcript]
        engine._agg = SpeechMetrics()
        for key, value in dict(state.get("metrics") or {}).items():
            if hasattr(engine._agg, key):
                setattr(engine._agg, key, value)
        return engine

    def add_delivery(self, user_text: str, audio_bytes: Optional[bytes] = None, src_ext: str = "webm") -> dict:
        """
        Silently record a chunk of the presenter's spoken delivery.

        The AI does NOT respond or interrupt during delivery.
        Runs acoustic analysis so pace/pronunciation scoring is grounded in
        the real audio. Returns a lightweight acknowledgment for the UI.
        """
        text = (user_text or "").strip()
        if text:
            self._delivery_parts.append(text)
            self._transcript.append({
                "role": "user",
                "text": text,
                "phase": "delivery",
                "timestamp": datetime.utcnow().isoformat(),
            })

        # Analyze this segment acoustically and fold into the aggregate
        self._accumulate_metrics(text, audio_bytes, src_ext)

        return {
            "recorded": bool(text),
            "delivery_word_count": sum(len(p.split()) for p in self._delivery_parts),
            "phase": "delivery",
        }

    def begin_qa(self, num_questions: int = 3) -> dict:
        """
        Generate audience Q&A questions based on slides + delivery.
        Returns the first question.
        """
        slides_summary = self._slides_summary()
        delivery_text = self._delivery_text() or "(no delivery captured)"

        prompt = QA_GENERATION_PROMPT.format(
            slides_summary=slides_summary,
            delivery_text=delivery_text,
            num_questions=num_questions,
        )

        raw = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are a curious audience member. Return only valid JSON.",
            max_tokens=512,
            temperature=0.6,
        )
        data = self._parse(raw)
        questions = data.get("questions", [])[:num_questions]

        if not questions:
            questions = ["Can you summarize your main point in one sentence?"]

        self._qa_questions = questions
        self._qa_index = 0

        first_q = self._qa_questions[0]
        self._transcript.append({
            "role": "assistant",
            "text": first_q,
            "phase": "qa_question",
            "timestamp": datetime.utcnow().isoformat(),
        })

        return {
            "phase": "qa",
            "question": first_q,
            "question_index": 0,
            "total_questions": len(self._qa_questions),
        }

    def answer_qa(self, user_text: str) -> dict:
        """
        Record the presenter's answer to the current Q&A question.
        Returns the next question, or signals that Q&A is complete.
        """
        answer = (user_text or "").strip()
        current_q = (
            self._qa_questions[self._qa_index]
            if self._qa_index < len(self._qa_questions)
            else ""
        )

        self._qa_answers.append({"question": current_q, "answer": answer})
        self._transcript.append({
            "role": "user",
            "text": answer,
            "phase": "qa_answer",
            "timestamp": datetime.utcnow().isoformat(),
        })

        self._qa_index += 1

        if self._qa_index < len(self._qa_questions):
            next_q = self._qa_questions[self._qa_index]
            self._transcript.append({
                "role": "assistant",
                "text": next_q,
                "phase": "qa_question",
                "timestamp": datetime.utcnow().isoformat(),
            })
            return {
                "phase": "qa",
                "question": next_q,
                "question_index": self._qa_index,
                "total_questions": len(self._qa_questions),
                "qa_complete": False,
            }

        return {
            "phase": "qa",
            "qa_complete": True,
            "total_questions": len(self._qa_questions),
        }

    def finish(self) -> dict:
        """Score first, then mark this attempt complete only on success."""
        self._finalize_metrics()
        metrics = self._agg.to_dict()
        duration = float(metrics.get("duration_seconds") or 0.0)

        if self.persistence is None:
            require_report_eligibility(
                self._transcript,
                speaking_duration_seconds=duration,
                minimum_turns=self.MINIMUM_TURNS,
            )
            report = self._score_report(metrics)
            if self._session_id:
                SessionRepository.complete(
                    self.db,
                    self._session_id,
                    self._transcript,
                    speaking_duration_seconds=duration,
                    minimum_turns=self.MINIMUM_TURNS,
                )
            return report

        claim = self.persistence.claim_finalization(self._session_id)
        if claim.is_replay:
            return dict(claim.replay_response or {})
        try:
            checkpoint = dict(claim.state.get("finalization_payload") or {})
            if checkpoint:
                report = checkpoint
            else:
                with self.persistence.heartbeat(self._session_id, claim):
                    report = self._score_report(metrics)
                # Persist the paid score before final effects so a retry never
                # charges the scoring model twice.
                checkpoint_state = self.snapshot()
                checkpoint_state["finalization_status"] = "processing"
                checkpoint_state["finalization_payload"] = report
                self.persistence.checkpoint_finalization(self._session_id, claim, checkpoint_state)
            return self.persistence.finalize(
                self._session_id,
                claim,
                self.snapshot(),
                report,
                transcript=self._transcript,
                minimum_turns=self.MINIMUM_TURNS,
                speaking_duration_seconds=duration,
            )
        except Exception:
            self.persistence.release_finalization(self._session_id, claim)
            raise

    def abandon(self) -> dict:
        """Close an unfinished rehearsal without a report or progress credit."""
        if not self._session_id:
            raise RuntimeError("Presentation not started.")
        if self.persistence is None:
            session = SessionRepository.abandon(self.db, self._session_id, self._transcript)
            return {
                "session_id": self._session_id,
                "status": session.status if session else "abandoned",
                "report": None,
            }
        return self.persistence.abandon(self._session_id)

    def _score_report(self, metrics: dict) -> dict:
        """Produce the strict report without writing durable side effects."""
        score: StrictScore = StrictScorer(
            self.persistence.scorer_db if self.persistence is not None else self.db,
            self.llm,
        ).score_presentation(
            session_id=self._session_id,
            slides_summary=self._slides_summary(),
            delivery_text=self._delivery_text(),
            qa_text=self._qa_text(),
            metrics_block=self._agg.summary_for_prompt(),
            metrics=metrics,
            persist=self.persistence is None,
        )
        return {
            "session_id": str(self._session_id),
            "mode": "presentation",
            "overall_score": score.overall_score,
            "category_scores": score.category_scores,
            "top_actions": score.top_actions,
            "strengths": score.strengths,
            "confidence_note": score.confidence_note,
            "summary": score.summary,
            "metrics": score.metrics,
        }

    def _accumulate_metrics(self, text: str, audio_bytes: Optional[bytes], src_ext: str) -> None:
        """Analyze a delivery segment and fold into the running aggregate."""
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
        """Compute derived metrics (WPM, pace, ratios) on the full aggregate."""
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

    # ── Internal helpers ──

    def _generate_plan(self) -> dict:
        prompt = PLAN_PROMPT.format(slides_summary=self._slides_summary())
        raw = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are a presentation coach. Return only valid JSON.",
            max_tokens=400,
            temperature=0.5,
        )
        data = self._parse(raw)
        return {
            "focus_points": data.get("focus_points", ["Speak clearly", "Cover each slide", "Finish strong"]),
            "opening_tip": data.get("opening_tip", "Start with a clear one-line overview."),
            "estimated_minutes": data.get("estimated_minutes", 2),
            "encouragement": data.get("encouragement", "You've got this — take your time."),
        }

    def _slides_summary(self) -> str:
        lines = []
        for s in self._slides:
            idx = s.get("index", "?")
            title = s.get("title", "")
            bullets = s.get("bullets", [])
            bullet_text = "; ".join(bullets[:8]) if bullets else s.get("text", "")[:300]
            lines.append(f"Slide {idx} — {title}: {bullet_text}")
        return "\n".join(lines)

    def _delivery_text(self) -> str:
        return "\n".join(self._delivery_parts)

    def _qa_text(self) -> str:
        if not self._qa_answers:
            return ""
        lines = []
        for qa in self._qa_answers:
            lines.append(f"Q: {qa['question']}\nA: {qa['answer']}")
        return "\n\n".join(lines)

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
