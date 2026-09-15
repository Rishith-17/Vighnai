"""Durable free-speech fundamentals engine."""

from __future__ import annotations

import random
import uuid
from typing import Optional

from sqlalchemy.orm import Session as DBSession

from app.aadhar_persistence import (
    AadharFinalizationClaim,
    AadharId,
    AadharPersistence,
    AadharPersistenceError,
    SQLAadharPersistence,
)
from app.aadhar_store import sha256_bytes
from app.azure_pronunciation import unavailable_pronunciation
from app.engines.strict_scorer import ScoreValidationError, StrictScore, StrictScorer
from app.llm_client import LLMClient
from app.repositories import (
    MIN_PARTICIPANT_SPEAKING_SECONDS,
    MIN_PARTICIPANT_WORDS,
    has_meaningful_participant_evidence,
    has_sufficient_participant_substance,
)
from app.speech_analysis import SpeechMetrics, aggregate_speech_metrics, analyze_audio

FREE_SPEECH_PROMPTS = [
    "Tell me about something you're interested in or working on right now.",
    "Describe your typical day, or talk about a recent experience.",
    "Explain something you know well to someone who's never heard of it.",
    "Talk about a goal you have and how you plan to reach it.",
    "Share your opinion on a topic you care about.",
]


def finalize_session(
    persistence: AadharPersistence,
    *,
    session_id: AadharId,
    claim: AadharFinalizationClaim,
    payload: dict,
    transcript: list[dict],
    metrics: dict,
) -> dict:
    """Compatibility seam retained for failure-injection tests."""
    return persistence.finalize(session_id, claim, payload, transcript, metrics)


class FundamentalsEngine:
    """Persistence-backed lifecycle; in-memory instances are only a warm LLM cache."""

    def __init__(self, persistence: AadharPersistence | DBSession, llm: Optional[LLMClient] = None):
        self.persistence: AadharPersistence = (
            SQLAadharPersistence(persistence)
            if isinstance(persistence, DBSession)
            else persistence
        )
        self.db = self.persistence.scorer_db
        self.llm = llm or LLMClient()
        self._session_id: Optional[AadharId] = None
        self._speech_parts: list[str] = []
        self._transcript: list[dict] = []
        self._agg = SpeechMetrics()
        self._segment_count = 0

    @property
    def session_id(self) -> Optional[AadharId]:
        return self._session_id

    def start_session(self) -> dict:
        prompt = random.choice(FREE_SPEECH_PROMPTS)
        session_id = self.persistence.create(topic=prompt)
        self._session_id = session_id
        return {
            "session_id": session_id,
            "prompt": prompt,
            "instruction": "Speak freely for about two minutes (or at least 220 words). I'll analyze your grammar, pronunciation, pace, and fluency.",
        }

    @classmethod
    def rehydrate(
        cls,
        persistence: AadharPersistence | DBSession,
        session_id: AadharId,
        llm: Optional[LLMClient] = None,
    ) -> "FundamentalsEngine":
        engine = cls(persistence, llm=llm)
        engine.persistence.load(session_id)
        engine._session_id = session_id
        engine._reload()
        return engine

    def add_speech(
        self,
        user_text: str,
        audio_bytes: Optional[bytes] = None,
        src_ext: str = "webm",
    ) -> dict:
        """Compatibility API that persists a generated durable section."""
        if self._session_id is None:
            raise AadharPersistenceError("Fundamentals session not found.")
        text = str(user_text or "").strip()
        section_id = f"legacy-{uuid.uuid4().hex}"
        request_hash = sha256_bytes(audio_bytes if audio_bytes is not None else text.encode("utf-8"))
        claim = self.persistence.claim_section(self._session_id, section_id, request_hash)
        self.persistence.checkpoint_transcript(self._session_id, claim, text)
        metrics = analyze_audio(audio_bytes or b"", text, src_ext=src_ext).to_dict()
        self.persistence.checkpoint_analysis(
            self._session_id,
            claim,
            metrics,
            unavailable_pronunciation("not_requested"),
        )
        response = self.persistence.complete_section(
            self._session_id,
            claim,
            metrics,
            unavailable_pronunciation("not_requested"),
            {"recorded": bool(text)},
        )
        self._reload()
        return response

    def finish(self) -> dict:
        """Score without side effects, then atomically finalize and cache replay."""
        if self._session_id is None:
            raise AadharPersistenceError("Fundamentals session not found.")
        claim = self.persistence.claim_finalization(self._session_id)
        if claim.is_replay:
            return dict(claim.replay_response or {})
        token = str(claim.claim_token)
        try:
            transcript, metrics, pronunciation = self.persistence.durable_evidence(self._session_id)
            if not has_meaningful_participant_evidence(transcript) or not has_sufficient_participant_substance(
                transcript, float(metrics.get("duration_seconds") or 0.0)
            ):
                raise ScoreValidationError(
                    f"Please speak for a little longer — at least {MIN_PARTICIPANT_WORDS} words or "
                    f"{int(MIN_PARTICIPANT_SPEAKING_SECONDS)} seconds are needed."
                )
            delivery_text = "\n".join(str(entry.get("text") or "") for entry in transcript).strip()
            if claim.checkpoint_payload:
                payload = dict(claim.checkpoint_payload)
            else:
                aggregate = aggregate_speech_metrics([metrics])
                snapshot = self.persistence.load(self._session_id)
                score: StrictScore = StrictScorer(self.persistence.scorer_db, self.llm).score_fundamentals(
                    session_id=self._session_id,
                    delivery_text=delivery_text,
                    metrics_block=aggregate.summary_for_prompt(),
                    metrics=metrics,
                    pronunciation_assessment=pronunciation,
                    topic=snapshot.topic,
                    persist=False,
                )
                payload = {
                    "session_id": self._session_id,
                    "mode": "fundamentals",
                    "overall_score": score.overall_score,
                    "category_scores": score.category_scores,
                    "top_actions": score.top_actions,
                    "strengths": score.strengths,
                    "confidence_note": score.confidence_note,
                    "summary": score.summary,
                    "corrected_examples": score.corrected_examples,
                    "metrics": metrics,
                    "pronunciation_assessment": pronunciation,
                    "vocabulary_recommendations": score.vocabulary_recommendations,
                    "communication_dimensions": score.communication_dimensions,
                    "payload_version": 2,
                }
                self.persistence.checkpoint_finalization(self._session_id, claim, payload)
            result = finalize_session(
                self.persistence,
                session_id=self._session_id,
                claim=claim,
                payload=payload,
                transcript=transcript,
                metrics=metrics,
            )
            self._reload()
            return result
        except Exception:
            self.persistence.release_finalization(self._session_id, token)
            raise

    def abandon(self) -> dict:
        if self._session_id is None:
            raise AadharPersistenceError("Fundamentals session not found.")
        return self.persistence.abandon(self._session_id)

    def snapshot(self) -> dict:
        if self._session_id is None:
            raise AadharPersistenceError("Fundamentals session not found.")
        current = self.persistence.load(self._session_id)
        return {
            "session_id": current.session_id,
            "status": current.status,
            "prompt": current.topic,
            "transcript": current.transcript,
            "metrics": current.metrics,
            "pronunciation_assessment": current.pronunciation,
            "section_count": len(current.transcript),
            "report": current.report,
        }

    def _reload(self) -> None:
        if self._session_id is None:
            return
        transcript, metrics, _pronunciation = self.persistence.durable_evidence(self._session_id)
        self._transcript = transcript
        self._speech_parts = [str(item.get("text") or "") for item in transcript]
        self._agg = aggregate_speech_metrics([metrics])
        self._segment_count = len(transcript)

    def _speech_text(self) -> str:
        return "\n".join(self._speech_parts)

    def _accumulate(self, segment: SpeechMetrics) -> None:
        """Compatibility helper that recomputes derived values on every segment."""
        self._agg = aggregate_speech_metrics([self._agg, segment])
        self._segment_count += 1

    def _finalize_agg(self) -> None:
        self._agg = aggregate_speech_metrics([self._agg])
