"""
Fundamentals Engine.

A focused practice mode for core spoken-English mechanics:
grammar, pronunciation, pace, and fluency.

Flow (free speech):
1. start_session() → creates the session, returns a light prompt/encouragement
2. add_speech(user_text, audio_bytes) → accumulates spoken text and runs
   acoustic analysis (WPM, pauses, fillers, stumbles, likely mispronunciations)
3. finish() → strict scoring via StrictScorer.score_fundamentals, grounded in
   the measured delivery metrics

The user just talks freely for ~1 minute; there's no back-and-forth chat.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session as DBSession

from app.llm_client import LLMClient
from app.repositories import SessionRepository
from app.engines.strict_scorer import StrictScorer, StrictScore
from app.speech_analysis import analyze_audio, SpeechMetrics


# A few neutral prompts to help users who don't know what to talk about.
FREE_SPEECH_PROMPTS = [
    "Tell me about something you're interested in or working on right now.",
    "Describe your typical day, or talk about a recent experience.",
    "Explain something you know well to someone who's never heard of it.",
    "Talk about a goal you have and how you plan to reach it.",
    "Share your opinion on a topic you care about.",
]


class FundamentalsEngine:
    """Manages a free-speech fundamentals practice session with strict scoring."""

    def __init__(self, db: DBSession, llm: Optional[LLMClient] = None):
        self.db = db
        self.llm = llm or LLMClient()

        self._session_id: Optional[int] = None
        self._speech_parts: list[str] = []
        self._transcript: list[dict] = []
        # Aggregate acoustic metrics across segments
        self._agg = SpeechMetrics()
        self._segment_count = 0

    @property
    def session_id(self) -> Optional[int]:
        return self._session_id

    def start_session(self) -> dict:
        """Start a fundamentals practice session."""
        import random

        session = SessionRepository.create(
            self.db,
            session_type="fundamentals",
            topic="Spoken English fundamentals",
            difficulty_level=3,
        )
        self._session_id = session.id

        prompt = random.choice(FREE_SPEECH_PROMPTS)
        return {
            "session_id": self._session_id,
            "prompt": prompt,
            "instruction": "Speak freely for about a minute. I'll analyze your grammar, pronunciation, pace, and fluency.",
        }

    def add_speech(self, user_text: str, audio_bytes: Optional[bytes] = None, src_ext: str = "webm") -> dict:
        """
        Record a chunk of free speech and analyze it acoustically.

        Metrics accumulate across chunks so a session can span multiple segments.
        """
        text = (user_text or "").strip()
        if text:
            self._speech_parts.append(text)
            self._transcript.append({
                "role": "user",
                "text": text,
                "timestamp": datetime.utcnow().isoformat(),
            })

        # Analyze this segment and fold into the aggregate
        seg = analyze_audio(audio_bytes or b"", text, src_ext=src_ext)
        self._accumulate(seg)

        return {
            "recorded": bool(text),
            "word_count": self._agg.word_count,
            "duration_seconds": round(self._agg.duration_seconds, 1),
            "words_per_minute": self._agg.words_per_minute,
            "pace_verdict": self._agg.pace_verdict,
            "filler_count": self._agg.filler_count,
        }

    def finish(self) -> dict:
        """Score the session's fundamentals and finalize."""
        if self._session_id:
            SessionRepository.complete(self.db, self._session_id, self._transcript)

        # Recompute WPM/pace on the aggregate now that all segments are in
        self._finalize_agg()

        scorer = StrictScorer(self.db, self.llm)
        score: StrictScore = scorer.score_fundamentals(
            session_id=self._session_id,
            delivery_text=self._speech_text(),
            metrics_block=self._agg.summary_for_prompt(),
            metrics=self._agg.to_dict(),
        )

        return {
            "session_id": self._session_id,
            "mode": "fundamentals",
            "overall_score": score.overall_score,
            "category_scores": score.category_scores,
            "top_actions": score.top_actions,
            "strengths": score.strengths,
            "confidence_note": score.confidence_note,
            "summary": score.summary,
            "corrected_examples": score.corrected_examples,
            "metrics": score.metrics,
        }

    # ── Internal helpers ──

    def _speech_text(self) -> str:
        return "\n".join(self._speech_parts)

    def _accumulate(self, seg: SpeechMetrics) -> None:
        """Fold a segment's metrics into the running aggregate."""
        self._segment_count += 1
        self._agg.duration_seconds += seg.duration_seconds
        self._agg.word_count += seg.word_count
        self._agg.filler_count += seg.filler_count
        self._agg.hedging_count += seg.hedging_count
        self._agg.stumble_count += seg.stumble_count
        self._agg.long_pause_count += seg.long_pause_count
        self._agg.total_pause_seconds += seg.total_pause_seconds
        # Merge lists (deduped)
        self._agg.filler_words_found = sorted(
            set(self._agg.filler_words_found) | set(seg.filler_words_found)
        )
        self._agg.likely_mispronounced = list(
            dict.fromkeys(self._agg.likely_mispronounced + seg.likely_mispronounced)
        )[:12]

    def _finalize_agg(self) -> None:
        """Compute derived metrics on the full aggregate."""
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
