"""Durable, adaptive project-presentation and defense engine for Tark.

Application code owns the coverage, maturity, budgeting, and lifecycle state.
The language model is used only by the final strict scorer; it never authorizes
state transitions or decides whether the defense is complete.
"""

from __future__ import annotations

import json
import re
import secrets
from datetime import datetime
from typing import Any, Optional

from sqlalchemy.orm import Session as DBSession

from app.engines.strict_scorer import StrictScore, StrictScorer
from app.llm_client import LLMClient
from app.speech_analysis import SpeechMetrics, _pace_verdict, analyze_audio
from app.tark_store import hash_access_token
from app.tark_persistence import (
    FINALIZE_OPERATION_ID,
    FINALIZE_OPERATION_KIND,
    SQLTarkPersistence,
    TarkPersistence,
    TarkPersistenceError,
)

TARK_STATE_SCHEMA_VERSION = 1
CLIENT_TURN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

PANEL_TYPES = {
    "investor": "an investor panel focused on market size, business model, revenue, competition, and whether this can scale into a real business",
    "technical": "a senior technical review panel focused on architecture, design trade-offs, scalability, edge cases, security, and correctness",
    "academic": "an academic thesis-defense committee focused on methodology, rigor, novelty, evidence, and limitations",
    "hackathon": "a hackathon judging panel focused on innovation, the live demo, real-world impact, and what was actually built vs. claimed",
}

COVERAGE_ORDER = (
    "project_problem_understanding",
    "personal_contribution",
    "important_decision",
    "trade_off",
    "evidence_or_results",
    "limitation_or_weakness",
)

COVERAGE_QUESTIONS = {
    "project_problem_understanding": "Whose problem did this solve, and what evidence showed that the problem was important enough to address?",
    "personal_contribution": "Be precise about your contribution: what did you personally own, build, or decide?",
    "important_decision": "What was the most important design decision, and what alternatives did you seriously consider?",
    "trade_off": "What did your chosen approach make worse or more expensive, and why was that trade-off acceptable?",
    "evidence_or_results": "What result can you substantiate, how did you measure it, and what would make you doubt that result?",
    "limitation_or_weakness": "What is the biggest current limitation or failure mode, and what is your realistic plan to address it?",
}

CROSS_EXAMINATION_QUESTIONS = (
    "Assume your strongest claim is wrong. What evidence would expose that quickly, and what would you do next?",
    "Defend your approach against a credible simpler alternative. What did you give up by not choosing it?",
    "Under a production failure or hostile review, which assumption in this project is most likely to break first?",
)

COVERAGE_SIGNALS = {
    "project_problem_understanding": (
        r"\b(problem|pain point|customer|user|users|need|onboarding|dropped? off|friction)\b",
        r"\bwhy (?:it|this) matters\b",
    ),
    "personal_contribution": (
        r"\b(i built|i owned|i led|my role|i designed|i implemented|i created|i was responsible)\b",
    ),
    "important_decision": (
        r"\b(chose|chosen|decided|decision|selected|opted|architecture|approach)\b",
        r"\b(rather than|instead of|compared)\b",
    ),
    "trade_off": (
        r"\b(trade[ -]?off|cost|downside|sacrifice|compromise|rather than|instead of|however)\b",
    ),
    "evidence_or_results": (
        r"\b(measured|metric|metrics|benchmark|result|results|reduced|improved|latency|conversion|percent|%)\b",
    ),
    "limitation_or_weakness": (
        r"\b(limitation|weakness|risk|not yet|needs? (?:more|to)|failure mode|incomplete|gap)\b",
    ),
}

MATURITY_SIGNALS = {
    "honesty_about_unknowns": (r"\b(i don'?t know|unknown|not yet known|need to validate|uncertain)\b",),
    "reasoning_under_uncertainty": (r"\b(because|therefore|so that|due to|based on|if .* then)\b",),
    "trade_off_reasoning": COVERAGE_SIGNALS["trade_off"],
    "limitation_awareness": COVERAGE_SIGNALS["limitation_or_weakness"],
    "reconciliation_under_challenge": (r"\b(revised|changed|updated|after feedback|I would change|reconsider)\b",),
}
UNSUPPORTED_BLUFFING = (r"\b(always|never|perfect|guarantee(?:d)?|zero risk|obviously)\b",)


class ProjectDefenseStateError(ValueError):
    """A durable Tark state cannot proceed safely."""


class ProjectDefenseEngine:
    """Code-owned state machine for one durable adaptive Tark defense."""

    def __init__(self, persistence: TarkPersistence | DBSession, llm: Optional[LLMClient] = None):
        # Raw SQLAlchemy sessions remain accepted only as a local/test compatibility
        # boundary. Production routes always inject a resolved TarkPersistence.
        self.persistence: TarkPersistence = (
            SQLTarkPersistence(persistence)
            if isinstance(persistence, DBSession)
            else persistence
        )
        self.db = self.persistence.scorer_db
        self.llm = llm or LLMClient()
        self._session_id: Optional[str | int] = None
        self._project: dict[str, Any] = {}
        self._panel_type = "technical"
        self._intensity = 3
        self._orchestrator: dict[str, Any] = {}
        self._coverage: dict[str, Any] = {}
        self._defense_maturity: dict[str, Any] = {}
        self._claims: list[dict[str, Any]] = []
        self._usage: dict[str, Any] = {}
        self._access_token_hash = ""
        self._opening_transcript: list[dict[str, Any]] = []
        self._transcript: list[dict[str, Any]] = []
        self._agg = SpeechMetrics()

    @property
    def session_id(self) -> Optional[str | int]:
        return self._session_id

    @property
    def phase(self) -> str:
        return str(self._orchestrator.get("phase", "presentation"))

    def start(self, project_info: dict, panel_type: str = "technical", intensity: int = 3) -> dict:
        """Create a canonical session and its first durable Tark snapshot."""
        if self._session_id is not None:
            raise ProjectDefenseStateError("This engine already owns a Tark session.")
        self._project = {key: str(value or "") for key, value in dict(project_info or {}).items()}
        self._panel_type = panel_type if panel_type in PANEL_TYPES else "technical"
        self._intensity = max(1, min(5, int(intensity)))
        title = self._project.get("title") or "your project"
        opening = (
            f"Welcome. We're here to review {title}. Please walk us through the problem, "
            "who has it, your solution, how it works, your personal contribution, one important "
            "decision, and one limitation. Take about 90 to 120 seconds."
        )
        self._orchestrator = {
            "phase": "presentation",
            "defense_stage": "main",
            "current_question": "",
            "current_question_stage": None,
            "question_index": 0,
            "turn_count": 0,
            "main_exchanges": 0,
            "cross_examination_exchanges": 0,
            "completion_reason": "",
            "main_defense_budget": {"minimum": 4, "target": 6, "maximum": 8},
            "cross_examination_budget": {"minimum": 2, "maximum": 3},
        }
        self._coverage = {key: {"status": "UNKNOWN", "sources": []} for key in COVERAGE_ORDER}
        self._defense_maturity = {
            "honesty_about_unknowns": "UNKNOWN",
            "reasoning_under_uncertainty": "UNKNOWN",
            "trade_off_reasoning": "UNKNOWN",
            "limitation_awareness": "UNKNOWN",
            "reconciliation_under_challenge": "UNKNOWN",
            "unsupported_bluffing": "UNKNOWN",
        }
        self._claims = []
        self._usage = {
            "application_llm_calls": 0,
            "scoring_llm_calls": 0,
            "fallback_count": 0,
            "accepted_turns": 0,
            "duplicate_turns": 0,
        }
        self._transcript = [self._entry("assistant", opening, "intro")]
        self._opening_transcript = list(self._transcript)
        token = secrets.token_urlsafe(32)
        self._access_token_hash = hash_access_token(token)
        initial_data = {
            **self.snapshot(),
            "finalization_status": "idle",
            "finalization_payload": None,
        }
        self._session_id = self.persistence.create(
            title=f"Project defense: {title}",
            intensity=self._intensity,
            data=initial_data,
        )
        return {
            "session_id": self._session_id,
            "access_token": token,
            "panel_type": self._panel_type,
            "intensity": self._intensity,
            "opening_message": opening,
            "project_title": title,
            "phase": self.phase,
        }

    @classmethod
    def rehydrate(
        cls, persistence: TarkPersistence | DBSession, session_id: str | int,
        llm: Optional[LLMClient] = None,
    ) -> "ProjectDefenseEngine":
        """Reload a real Tark session without creating a shadow session."""
        resolved: TarkPersistence = (
            SQLTarkPersistence(persistence)
            if isinstance(persistence, DBSession)
            else persistence
        )
        try:
            snapshot = resolved.load(session_id)
        except TarkPersistenceError as exc:
            raise ProjectDefenseStateError(str(exc)) from exc
        state = snapshot.data
        if int(state.get("schema_version") or 0) != TARK_STATE_SCHEMA_VERSION:
            raise ProjectDefenseStateError("Unsupported Tark state schema version.")
        engine = cls(resolved, llm=llm)
        engine._session_id = snapshot.session_id
        config = dict(state.get("config") or {})
        engine._project = dict(config.get("project") or {})
        engine._panel_type = str(config.get("panel_type") or "technical")
        engine._intensity = int(config.get("intensity") or 3)
        engine._orchestrator = dict(state.get("orchestrator_state") or {})
        engine._coverage = dict(state.get("coverage") or {})
        engine._defense_maturity = dict(state.get("defense_maturity") or {})
        engine._claims = list(state.get("claims") or [])
        engine._usage = dict(state.get("usage") or {})
        engine._access_token_hash = str(state.get("access_token_hash") or "")
        engine._transcript = list(snapshot.transcript)
        engine._opening_transcript = [
            dict(entry) for entry in state.get("opening_transcript") or engine._transcript[:1]
        ]
        engine._agg = cls._metrics_from_dict(dict(state.get("metrics") or {}))
        engine._ensure_phase2_state()
        return engine

    @classmethod
    def rehydrate_with_persistence(
        cls, persistence: TarkPersistence, session_id: str | int,
        llm: Optional[LLMClient] = None,
    ) -> "ProjectDefenseEngine":
        return cls.rehydrate(persistence, session_id, llm=llm)

    def add_presentation(
        self,
        user_text: str,
        audio_bytes: Optional[bytes] = None,
        src_ext: str = "webm",
        *,
        persist: bool = True,
    ) -> dict:
        self._require_phase("presentation")
        text = str(user_text or "").strip()
        if text:
            self._transcript.append(self._entry("user", text, "presentation"))
            self._orchestrator["turn_count"] = int(self._orchestrator.get("turn_count", 0)) + 1
            self._usage["accepted_turns"] = int(self._usage.get("accepted_turns", 0)) + 1
            self._observe_defense_evidence(text, "presentation")
        self._accumulate_metrics(text, audio_bytes, src_ext)
        if persist:
            self._persist_snapshot()
        return {
            "recorded": bool(text),
            "presentation_word_count": sum(
                len(str(entry.get("text") or "").split())
                for entry in self._transcript
                if entry.get("phase") == "presentation" and entry.get("role") == "user"
            ),
        }

    def begin_grill(self, *, persist: bool = True) -> dict:
        """Begin the adaptive defense once; a repeat returns the durable current state."""
        self._ensure_phase2_state()
        if self.phase == "panel_review":
            return self.current_grill_response()
        self._require_phase("presentation")
        self._orchestrator["phase"] = "panel_review"
        self._orchestrator["defense_stage"] = "main"
        question = self._select_next_question()
        self._set_panel_question(question, "main")
        if persist:
            self._persist_snapshot()
        return self.current_grill_response()

    def answer(
        self,
        user_text: str,
        audio_bytes: Optional[bytes] = None,
        src_ext: str = "webm",
        *,
        persist: bool = True,
    ) -> dict:
        self._require_phase("panel_review")
        self._ensure_phase2_state()
        if self._orchestrator.get("defense_stage") == "complete":
            raise ProjectDefenseStateError("The adaptive defense is already complete.")
        answer_text = str(user_text or "").strip()
        active_stage = str(self._orchestrator.get("current_question_stage") or "main")
        self._transcript.append(self._entry("user", answer_text, "panel_answer"))
        self._accumulate_metrics(answer_text, audio_bytes, src_ext)
        self._orchestrator["turn_count"] = int(self._orchestrator.get("turn_count", 0)) + 1
        self._usage["accepted_turns"] = int(self._usage.get("accepted_turns", 0)) + 1
        self._orchestrator["question_index"] = int(self._orchestrator.get("question_index", 0)) + 1
        if active_stage == "cross_examination":
            self._orchestrator["cross_examination_exchanges"] = int(
                self._orchestrator.get("cross_examination_exchanges", 0)
            ) + 1
        else:
            self._orchestrator["main_exchanges"] = int(self._orchestrator.get("main_exchanges", 0)) + 1
        self._observe_defense_evidence(answer_text, active_stage)

        next_question = self._select_next_question()
        if next_question:
            self._set_panel_question(next_question, str(self._orchestrator.get("defense_stage") or "main"))
        else:
            self._orchestrator["current_question"] = ""
            self._orchestrator["current_question_stage"] = None
        if persist:
            self._persist_snapshot()
        return self.current_grill_response()

    def current_grill_response(self) -> dict[str, Any]:
        self._ensure_phase2_state()
        main_budget = dict(self._orchestrator.get("main_defense_budget") or {})
        cross_budget = dict(self._orchestrator.get("cross_examination_budget") or {})
        complete = self._orchestrator.get("defense_stage") == "complete"
        return {
            "phase": "grill",
            "question": "" if complete else str(self._orchestrator.get("current_question") or ""),
            "question_index": int(self._orchestrator.get("question_index", 0)),
            "total_questions": int(main_budget.get("maximum", 8)) + int(cross_budget.get("maximum", 3)),
            "grill_complete": complete,
            "defense_stage": str(self._orchestrator.get("defense_stage") or "main"),
            "main_exchanges": int(self._orchestrator.get("main_exchanges", 0)),
            "cross_examination_exchanges": int(self._orchestrator.get("cross_examination_exchanges", 0)),
            "main_exchange_range": [int(main_budget.get("minimum", 4)), int(main_budget.get("maximum", 8))],
            "cross_examination_range": [int(cross_budget.get("minimum", 2)), int(cross_budget.get("maximum", 3))],
        }

    def get_public_state(self) -> dict[str, Any]:
        title = str(self._project.get("title") or "your project")
        return {
            "session_id": self._session_id,
            "status": self._session_status(),
            "phase": self.phase,
            "panel_type": self._panel_type,
            "intensity": self._intensity,
            "project_title": title,
            "turn_count": int(self._orchestrator.get("turn_count", 0)),
            "grill": self.current_grill_response() if self.phase == "panel_review" else None,
            "transcript": [
                {key: entry.get(key) for key in ("role", "text", "timestamp", "phase")}
                for entry in self._transcript
            ],
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "schema_version": TARK_STATE_SCHEMA_VERSION,
            "access_token_hash": self._access_token_hash,
            "opening_transcript": self._opening_transcript,
            "config": {"project": self._project, "panel_type": self._panel_type, "intensity": self._intensity},
            "orchestrator_state": self._orchestrator,
            "coverage": self._coverage,
            "defense_maturity": self._defense_maturity,
            "claims": self._claims,
            "usage": self._usage,
            "metrics": self._agg.to_dict(),
            "transcript": self._transcript,
        }

    def finish(self) -> dict:
        if not self._session_id:
            raise ProjectDefenseStateError("Tark session has not started.")
        try:
            snapshot = self.persistence.load(self._session_id)
        except TarkPersistenceError as exc:
            raise ProjectDefenseStateError(str(exc)) from exc
        if snapshot.status == "abandoned":
            raise ProjectDefenseStateError("An abandoned Tark session cannot be completed.")
        if snapshot.report:
            return dict(snapshot.report)
        lifecycle = dict(snapshot.data.get("orchestrator_state") or {})
        main_budget = dict(lifecycle.get("main_defense_budget") or {})
        cross_budget = dict(lifecycle.get("cross_examination_budget") or {})
        minimum_main = max(4, int(main_budget.get("minimum", 4)))
        minimum_cross = max(2, int(cross_budget.get("minimum", 2)))
        lifecycle_complete = (
            lifecycle.get("phase") == "panel_review"
            and lifecycle.get("defense_stage") == "complete"
            and int(lifecycle.get("main_exchanges", 0)) >= minimum_main
            and int(lifecycle.get("cross_examination_exchanges", 0)) >= minimum_cross
        )
        if not lifecycle_complete:
            raise ProjectDefenseStateError(
                "Complete the panel review, including the required main-defense and "
                "cross-examination exchanges, before requesting a report. No report was saved."
            )
        self._finalize_metrics()
        try:
            claim = self.persistence.claim_finalization(self._session_id)
        except TarkPersistenceError as exc:
            raise ProjectDefenseStateError(str(exc)) from exc
        if claim.is_replay:
            return dict(claim.replay_response or {})
        token = str(claim.claim_token)
        try:
            checkpoint_payload = claim.state.get("finalization_payload")
            if checkpoint_payload:
                payload = dict(checkpoint_payload)
            else:
                self._usage["scoring_llm_calls"] = int(self._usage.get("scoring_llm_calls", 0)) + 1
                with self.persistence.heartbeat(
                    self._session_id,
                    FINALIZE_OPERATION_ID,
                    FINALIZE_OPERATION_KIND,
                    token,
                ):
                    score: StrictScore = StrictScorer(
                        self.persistence.scorer_db, self.llm
                    ).score_project_defense(
                        session_id=self._session_id,
                        project_summary=self._project_summary(),
                        panel_type=self._panel_type,
                        transcript_text=self._transcript_text(),
                        metrics_block=self._agg.summary_for_prompt(),
                        metrics=self._agg.to_dict(),
                        defense_context=self._defense_context(),
                        persist=False,
                    )
                payload = {
                    "session_id": self._session_id,
                    "mode": "project_defense",
                    "overall_score": score.overall_score,
                    "category_scores": score.category_scores,
                    "top_actions": score.top_actions,
                    "strengths": score.strengths,
                    "poke_holes": score.poke_holes,
                    "confidence_note": score.confidence_note,
                    "summary": score.summary,
                    "metrics": self._agg.to_dict(),
                    "defense_summary": self._report_defense_summary(),
                    "payload_version": 2,
                }
                checkpoint_data = self.snapshot()
                checkpoint_data["schema_version"] = TARK_STATE_SCHEMA_VERSION
                checkpoint_data["access_token_hash"] = snapshot.data.get("access_token_hash", "")
                checkpoint_data["finalization_status"] = "processing"
                checkpoint_data["finalization_payload"] = payload
                self.persistence.checkpoint_finalization(
                    self._session_id, claim, checkpoint_data
                )
            final_data = self.snapshot()
            final_data["schema_version"] = TARK_STATE_SCHEMA_VERSION
            final_data["access_token_hash"] = snapshot.data.get("access_token_hash", "")
            final_data["finalization_payload"] = payload
            final_data["finalization_status"] = "processing"
            return self.persistence.finalize(
                self._session_id, claim, final_data, self._transcript, payload
            )
        except Exception:
            self.persistence.release_finalization(self._session_id, token)
            raise

    def abandon(self) -> dict:
        if not self._session_id:
            raise ProjectDefenseStateError("Tark session has not started.")
        try:
            return self.persistence.abandon(
                self._session_id, self.snapshot(), self._transcript
            )
        except TarkPersistenceError as exc:
            raise ProjectDefenseStateError(str(exc)) from exc

    def _ensure_phase2_state(self) -> None:
        """Upgrade in-memory Phase 1 snapshots without changing their schema version."""
        if not self._orchestrator:
            self._orchestrator = {"phase": "presentation"}
        main_budget = dict(self._orchestrator.get("main_defense_budget") or {})
        cross_budget = dict(self._orchestrator.get("cross_examination_budget") or {})
        self._orchestrator["main_defense_budget"] = {
            "minimum": max(4, int(main_budget.get("minimum", 4))),
            "target": max(6, int(main_budget.get("target", 6))),
            "maximum": max(8, int(main_budget.get("maximum", 8))),
        }
        self._orchestrator["cross_examination_budget"] = {
            "minimum": max(2, int(cross_budget.get("minimum", 2))),
            "maximum": max(3, int(cross_budget.get("maximum", 3))),
        }
        self._orchestrator.setdefault("defense_stage", "main")
        self._orchestrator.setdefault("main_exchanges", int(self._orchestrator.get("question_index", 0)))
        self._orchestrator.setdefault("cross_examination_exchanges", 0)
        self._orchestrator.setdefault("completion_reason", "")
        legacy_questions = list(self._orchestrator.get("questions") or [])
        legacy_index = int(self._orchestrator.get("question_index", 0))
        self._orchestrator.setdefault(
            "current_question",
            legacy_questions[legacy_index] if legacy_index < len(legacy_questions) else "",
        )
        self._orchestrator.setdefault("current_question_stage", "main" if self._orchestrator.get("current_question") else None)
        for key in COVERAGE_ORDER:
            item = self._coverage.get(key)
            if not isinstance(item, dict):
                item = {}
            self._coverage[key] = {
                "status": str(item.get("status") or "UNKNOWN"),
                "sources": list(item.get("sources") or [])[-3:],
            }
        for key in (
            "honesty_about_unknowns", "reasoning_under_uncertainty", "trade_off_reasoning",
            "limitation_awareness", "reconciliation_under_challenge", "unsupported_bluffing",
        ):
            self._defense_maturity.setdefault(key, "UNKNOWN")

    def _observe_defense_evidence(self, text: str, phase: str) -> None:
        normalized = text.lower()
        excerpt = re.sub(r"\s+", " ", text).strip()[:240]
        turn = int(self._orchestrator.get("turn_count", 0))
        for area, patterns in COVERAGE_SIGNALS.items():
            if any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns):
                item = self._coverage[area]
                item["status"] = "OBSERVED"
                sources = list(item.get("sources") or [])
                if not any(source.get("turn") == turn and source.get("phase") == phase for source in sources if isinstance(source, dict)):
                    sources.append({"turn": turn, "phase": phase, "excerpt": excerpt})
                item["sources"] = sources[-3:]
                self._append_claim("coverage", area, phase, excerpt)
        for signal, patterns in MATURITY_SIGNALS.items():
            if any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns):
                self._defense_maturity[signal] = "OBSERVED"
                self._append_claim("maturity", signal, phase, excerpt)
        unsupported_bluffing = any(
            re.search(pattern, normalized, re.IGNORECASE) for pattern in UNSUPPORTED_BLUFFING
        ) and not re.search(
            r"\b(?:not|would not|rather than|cannot)\s+(?:always|never|perfect|guarantee(?:d)?|zero risk|obviously)\b",
            normalized,
            re.IGNORECASE,
        )
        if unsupported_bluffing:
            self._defense_maturity["unsupported_bluffing"] = "CONCERN"
            self._append_claim("maturity", "unsupported_bluffing", phase, excerpt)
        elif self._defense_maturity.get("unsupported_bluffing") == "UNKNOWN" and self._has_grounded_evidence(normalized):
            self._defense_maturity["unsupported_bluffing"] = "OBSERVED"

    def _append_claim(self, kind: str, key: str, phase: str, excerpt: str) -> None:
        record = {"kind": kind, "key": key, "phase": phase, "turn": int(self._orchestrator.get("turn_count", 0)), "excerpt": excerpt}
        if record not in self._claims:
            self._claims.append(record)
            self._claims = self._claims[-30:]

    @staticmethod
    def _has_grounded_evidence(text: str) -> bool:
        return bool(re.search(r"\b(measured|metric|benchmark|because|tested|compared|percent|%)\b", text, re.IGNORECASE))

    def _select_next_question(self) -> str:
        stage = str(self._orchestrator.get("defense_stage") or "main")
        main = int(self._orchestrator.get("main_exchanges", 0))
        cross = int(self._orchestrator.get("cross_examination_exchanges", 0))
        main_budget = dict(self._orchestrator.get("main_defense_budget") or {})
        cross_budget = dict(self._orchestrator.get("cross_examination_budget") or {})
        minimum_main = int(main_budget.get("minimum", 4))
        target_main = int(main_budget.get("target", 6))
        maximum_main = int(main_budget.get("maximum", 8))
        minimum_cross = int(cross_budget.get("minimum", 2))
        maximum_cross = int(cross_budget.get("maximum", 3))

        if stage == "main":
            if main >= maximum_main or (main >= minimum_main and self._coverage_is_sufficient()) or main >= target_main:
                self._orchestrator["defense_stage"] = "cross_examination"
                return self._select_next_question()
            missing = self._weakest_coverage_area()
            return COVERAGE_QUESTIONS[missing]

        if stage == "cross_examination":
            if cross >= maximum_cross or (cross >= minimum_cross and self._coverage_is_sufficient()):
                self._orchestrator["defense_stage"] = "complete"
                self._orchestrator["completion_reason"] = (
                    "sufficient_coverage" if self._coverage_is_sufficient() else "cross_examination_budget_reached"
                )
                return ""
            question = CROSS_EXAMINATION_QUESTIONS[cross % len(CROSS_EXAMINATION_QUESTIONS)]
            return question

        return ""

    def _weakest_coverage_area(self) -> str:
        for key in COVERAGE_ORDER:
            if self._coverage.get(key, {}).get("status") != "OBSERVED":
                return key
        # Once the baseline is covered, revisit the least defensible evidence area.
        return "evidence_or_results"

    def _coverage_is_sufficient(self) -> bool:
        return all(self._coverage.get(key, {}).get("status") == "OBSERVED" for key in COVERAGE_ORDER)

    def _set_panel_question(self, question: str, stage: str) -> None:
        self._orchestrator["current_question"] = question
        self._orchestrator["current_question_stage"] = stage
        self._transcript.append(self._entry("assistant", question, "cross_examination" if stage == "cross_examination" else "panel_question"))

    def _report_defense_summary(self) -> dict[str, Any]:
        return {
            "completion": "complete" if self._orchestrator.get("defense_stage") == "complete" else "partial",
            "completion_reason": str(self._orchestrator.get("completion_reason") or "ended_by_candidate"),
            "main_exchanges": int(self._orchestrator.get("main_exchanges", 0)),
            "cross_examination_exchanges": int(self._orchestrator.get("cross_examination_exchanges", 0)),
            "coverage": {key: str(self._coverage.get(key, {}).get("status") or "UNKNOWN") for key in COVERAGE_ORDER},
            "defense_maturity": dict(self._defense_maturity),
        }

    def _defense_context(self) -> str:
        summary = self._report_defense_summary()
        coverage = ", ".join(f"{key}={value}" for key, value in summary["coverage"].items())
        maturity = ", ".join(f"{key}={value}" for key, value in summary["defense_maturity"].items())
        return (
            "CODE-OWNED DEFENSE EVIDENCE (not model-generated):\n"
            f"Completion: {summary['completion']} ({summary['completion_reason']})\n"
            f"Main exchanges: {summary['main_exchanges']}; cross-examination exchanges: {summary['cross_examination_exchanges']}\n"
            f"Coverage: {coverage}\nDefense maturity: {maturity}"
        )

    def _persist_snapshot(self) -> None:
        if not self._session_id:
            raise ProjectDefenseStateError("Tark session has not started.")
        try:
            self.persistence.persist_snapshot(
                self._session_id, self.snapshot(), self._transcript
            )
        except TarkPersistenceError as exc:
            raise ProjectDefenseStateError(str(exc)) from exc

    def _session_status(self) -> str:
        if not self._session_id:
            return "missing"
        try:
            return self.persistence.load(self._session_id).status
        except TarkPersistenceError:
            return "missing"

    def _require_phase(self, expected: str) -> None:
        if not self._session_id:
            raise ProjectDefenseStateError("Tark session has not started.")
        if self.phase != expected:
            raise ProjectDefenseStateError(f"Tark is not in the {expected} phase.")
        if self._session_status() != "active":
            raise ProjectDefenseStateError("Tark session is not active.")

    @staticmethod
    def _entry(role: str, text: str, phase: str) -> dict[str, str]:
        return {"role": role, "text": text, "phase": phase, "timestamp": datetime.utcnow().isoformat()}

    def _project_summary(self) -> str:
        labels = (
            ("Title", "title"), ("Problem", "problem"), ("Solution", "solution"),
            ("Tech/Stack", "tech"), ("Your role", "role"), ("Results", "results"), ("Notes", "notes"),
        )
        lines = [f"{label}: {str(self._project.get(key) or '').strip()}" for label, key in labels if str(self._project.get(key) or '').strip()]
        return "\n".join(lines) or "(no project details provided)"

    def _presentation_text(self) -> str:
        return "\n".join(
            str(entry.get("text") or "") for entry in self._transcript
            if entry.get("role") == "user" and entry.get("phase") == "presentation"
        )

    def _transcript_text(self) -> str:
        lines = []
        for entry in self._transcript:
            phase = str(entry.get("phase") or "")
            if entry.get("role") == "user":
                label = "PRESENTER" if phase == "presentation" else "PRESENTER (answer)"
            else:
                label = "PANEL"
            lines.append(f"{label}: {entry.get('text', '')}")
        return "\n".join(lines)

    def _accumulate_metrics(self, text: str, audio_bytes: Optional[bytes], src_ext: str) -> None:
        segment = analyze_audio(audio_bytes or b"", text, src_ext=src_ext)
        self._agg.duration_seconds += segment.duration_seconds
        self._agg.word_count += segment.word_count
        self._agg.filler_count += segment.filler_count
        self._agg.stumble_count += segment.stumble_count
        self._agg.long_pause_count += segment.long_pause_count
        self._agg.total_pause_seconds += segment.total_pause_seconds
        self._agg.filler_words_found = sorted(set(self._agg.filler_words_found) | set(segment.filler_words_found))

    def _finalize_metrics(self) -> None:
        duration = self._agg.duration_seconds
        if duration >= 1.0 and self._agg.word_count > 0:
            self._agg.words_per_minute = round(self._agg.word_count / (duration / 60.0), 1)
            self._agg.filler_rate_per_min = round(self._agg.filler_count / (duration / 60.0), 1)
        elif self._agg.word_count > 0 and self._agg.words_per_minute == 0:
            self._agg.words_per_minute = 140.0
        self._agg.pace_verdict = _pace_verdict(self._agg.words_per_minute)

    @staticmethod
    def _metrics_from_dict(data: dict[str, Any]) -> SpeechMetrics:
        metrics = SpeechMetrics()
        for key, value in data.items():
            if hasattr(metrics, key):
                setattr(metrics, key, value)
        return metrics

    @staticmethod
    def _parse(raw: Any) -> dict[str, Any]:
        if not isinstance(raw, str):
            return {}
        text = raw.strip()
        if text.startswith("```json"):
            text = text[7:]
        if text.startswith("```"):
            text = text[3:]
        if text.endswith("```"):
            text = text[:-3]
        try:
            value = json.loads(text.strip())
            return value if isinstance(value, dict) else {}
        except json.JSONDecodeError:
            return {}


def list_panel_types() -> list[dict[str, str]]:
    return [
        {"key": "investor", "title": "Investor Pitch", "focus": "Market, business model, scale"},
        {"key": "technical", "title": "Technical Review", "focus": "Architecture, trade-offs, security"},
        {"key": "academic", "title": "Academic Defense", "focus": "Methodology, rigor, novelty"},
        {"key": "hackathon", "title": "Hackathon Judge", "focus": "Innovation, demo, impact"},
    ]
