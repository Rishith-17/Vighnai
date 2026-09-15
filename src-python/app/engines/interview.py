"""Durable deterministic orchestration for the Mulaqat adaptive interview."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import datetime
from typing import Any, Optional

from sqlalchemy.orm import Session as DBSession

from app.adaptive_interview_store import finalize_interview, hash_access_token
from app.engines.strict_scorer import StrictScorer
from app.interview_blueprint import InterviewBlueprint, build_interview_blueprint, validate_setup
from app.interview_persistence import (
    InterviewFinalizationClaim,
    InterviewPersistence,
    InterviewPersistenceError,
    InterviewTurnClaim,
    SQLInterviewPersistence,
)
from app.llm_client import ConversationContext, LLMClient
from app.speech_analysis import SpeechMetrics, _pace_verdict, analyze_audio

STATE_SCHEMA_VERSION = 1
EVIDENCE_STATUSES = {"OBSERVED", "INFERRED", "UNKNOWN"}
VALID_ACTIONS = {"probe", "advance", "challenge"}
CLIENT_TURN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

# Kept as public compatibility aliases for older imports. New orchestration uses
# blueprint rounds rather than this former fixed script.
INTERVIEW_PHASES = [
    "introduction", "tell_me_about_yourself", "background", "projects",
    "behavioral", "problem_solving", "pressure", "closing",
]
PHASE_INSTRUCTIONS = {phase: phase.replace("_", " ").title() for phase in INTERVIEW_PHASES}

DECISION_PROMPT = """MULAQAT_ADAPTIVE_DECISION_V1
You are an interview evaluator, not a chatbot. Evaluate only the latest candidate answer and propose one concise spoken follow-up question.

SETUP: {setup}
CURRENT ROUND: {round_context}
CURRENT COMPETENCY: {competency}
CURRENT DIFFICULTY: {difficulty}/5
PROBES USED: {probes}/{max_probes}
CURRENT EVIDENCE: {evidence}
RECENT TRANSCRIPT: {recent_context}
LATEST ANSWER: {answer}
RESUME CONTEXT: {resume_context}
JOB DESCRIPTION: {job_description}

Return ONLY JSON with exactly these fields:
{{
  "answer_summary": "one factual sentence",
  "evidence_updates": [{{"competency": "{competency}", "status": "OBSERVED|INFERRED|UNKNOWN", "note": "brief answer-grounded note"}}],
  "recommended_action": "probe|advance|challenge",
  "difficulty_signal": "lower|steady|raise",
  "spoken_question": "one concise interview question"
}}
Do not answer for the candidate. Do not use generic chat. For system design, ask for spoken reasoning and never request code."""


class InterviewStateError(ValueError):
    """Raised when a canonical adaptive interview cannot be loaded or transitioned."""


class InterviewEngine:
    """State-machine owner for one durable Mulaqat interview session."""

    def __init__(
        self,
        db: Optional[DBSession] = None,
        llm: Optional[LLMClient] = None,
        *,
        persistence: Optional[InterviewPersistence] = None,
    ):
        if persistence is None:
            if db is None:
                raise ValueError("Interview persistence is required.")
            persistence = SQLInterviewPersistence(db)
        self.persistence = persistence
        self.db = persistence.scorer_db
        self.llm = llm or LLMClient()
        self._session_id: Optional[str | int] = None
        self._config: dict[str, Any] = {}
        self._blueprint: Optional[InterviewBlueprint] = None
        self._orchestrator: dict[str, Any] = {}
        self._evidence: dict[str, dict[str, Any]] = {}
        self._usage: dict[str, int] = {}
        self._turn_responses: dict[str, dict[str, Any]] = {}
        self._access_token_hash = ""
        self._finalization_status = "idle"
        self._finalization_payload: Optional[dict[str, Any]] = None
        self._transcript: list[dict[str, Any]] = []
        self._agg = SpeechMetrics()
        self._resume_context = ""
        self._context: Optional[ConversationContext] = None
        # Compatibility attributes retained for direct legacy tests/callers.
        self._difficulty = 3
        self._current_phase_index = 0
        self._turns_in_phase = 0

    @property
    def session_id(self) -> Optional[str | int]:
        return self._session_id

    @property
    def current_phase(self) -> str:
        round_ = self._current_round
        return round_.id if round_ else "closing"

    @property
    def _current_round(self):
        if not self._blueprint or not self._blueprint.rounds:
            return None
        index = min(int(self._orchestrator.get("round_index", 0)), len(self._blueprint.rounds) - 1)
        return self._blueprint.rounds[index]

    @property
    def current_competency(self) -> str:
        round_ = self._current_round
        if not round_:
            return "closing"
        index = min(int(self._orchestrator.get("competency_index", 0)), len(round_.objectives) - 1)
        return round_.objectives[index]

    def start_session(self, difficulty: int = 3) -> dict:
        """Compatibility wrapper using profile defaults and a recruiter format."""
        profile = self.persistence.profile_context()
        return self.start({
            "interview_type": "recruiter",
            "role_family": "software",
            "target_role": profile.get("target_role") or "Software Engineer",
            "seniority": "mid",
            "duration": 20,
            "difficulty": difficulty,
        })

    def start(self, setup: dict[str, Any]) -> dict:
        """Create exactly one canonical session and its durable state snapshot."""
        if self._session_id is not None:
            raise InterviewStateError("This engine already owns an interview session.")
        self._config = validate_setup(setup)
        self._blueprint = build_interview_blueprint(self._config)
        self._difficulty = self._blueprint.initial_difficulty
        self._resume_context = self._load_resume_context(self._config.get("resume_artifact_id"))

        self._orchestrator = {
            "round_index": 0,
            "competency_index": 0,
            "probes_used": 0,
            "round_turns": 0,
            "turn_count": 0,
            "current_difficulty": self._difficulty,
            "represented_rounds": [],
            "observed_rounds": [],
            "blueprint_complete": False,
        }
        self._evidence = {
            objective: {"status": "UNKNOWN", "notes": [], "turns": 0}
            for round_ in self._blueprint.rounds
            for objective in round_.objectives
        }
        self._usage = {
            "application_llm_calls": 0,
            "scoring_llm_calls": 0,
            "fallback_count": 0,
            "accepted_turns": 0,
            "duplicate_turns": 0,
        }
        opening = self._opening_question()
        self._context = ConversationContext(system_prompt=self._compatibility_prompt())
        self._context.add_assistant_message(opening)
        self._transcript = [self._entry("assistant", opening)]

        access_token = secrets.token_urlsafe(32)
        self._access_token_hash = hash_access_token(access_token)
        self._session_id = self.persistence.create(
            title=f"{self._config['interview_type']} interview — {self._config['target_role']}",
            difficulty=self._difficulty,
            resume_artifact_id=self._config.get("resume_artifact_id"),
            data={
                "schema_version": STATE_SCHEMA_VERSION,
                "access_token_hash": self._access_token_hash,
                "state_version": 0,
                "finalization_status": "idle",
                "config": self._config,
                "blueprint": self._blueprint.to_dict(),
                "orchestrator_state": self._orchestrator,
                "evidence": self._evidence,
                "usage": self._usage,
                "turn_responses": {},
                "metrics": self._agg.to_dict(),
                "transcript": self._transcript,
            },
        )
        return {
            "session_id": self._session_id,
            "access_token": access_token,
            "opening_message": opening,
            "phase": self.current_phase,
            "round": self.current_phase,
            "competency": self.current_competency,
            "difficulty": self._difficulty,
            "blueprint": self._blueprint.to_dict(),
        }

    @classmethod
    def rehydrate(
        cls, db: DBSession, session_id: int, llm: Optional[LLMClient] = None
    ) -> "InterviewEngine":
        """Load an existing SQL-backed interview for compatibility callers."""
        return cls.rehydrate_with_persistence(
            SQLInterviewPersistence(db), session_id, llm=llm
        )

    @classmethod
    def rehydrate_with_persistence(
        cls,
        persistence: InterviewPersistence,
        session_id: str | int,
        llm: Optional[LLMClient] = None,
    ) -> "InterviewEngine":
        """Load an existing canonical interview; never creates a replacement session."""
        try:
            snapshot = persistence.load(session_id)
        except InterviewPersistenceError as exc:
            raise InterviewStateError(str(exc)) from exc
        data = snapshot.data
        if int(data.get("schema_version") or 0) != STATE_SCHEMA_VERSION:
            raise InterviewStateError("Unsupported interview state schema version.")

        engine = cls(llm=llm, persistence=persistence)
        engine._session_id = snapshot.session_id
        engine._config = dict(data.get("config") or {})
        engine._blueprint = InterviewBlueprint.from_dict(dict(data.get("blueprint") or {}))
        engine._orchestrator = dict(data.get("orchestrator_state") or {})
        engine._evidence = dict(data.get("evidence") or {})
        engine._usage = dict(data.get("usage") or {})
        engine._turn_responses = dict(data.get("turn_responses") or {})
        engine._access_token_hash = str(data.get("access_token_hash") or "")
        engine._finalization_status = str(data.get("finalization_status") or "idle")
        engine._finalization_payload = (
            dict(data["finalization_payload"])
            if data.get("finalization_payload") else None
        )
        engine._transcript = list(snapshot.transcript)
        engine._agg = engine._metrics_from_dict(dict(data.get("metrics") or {}))
        engine._difficulty = int(engine._orchestrator.get("current_difficulty", engine._config.get("difficulty", 3)))
        engine._current_phase_index = int(engine._orchestrator.get("round_index", 0))
        engine._turns_in_phase = int(engine._orchestrator.get("round_turns", 0))
        engine._resume_context = engine._load_resume_context(engine._config.get("resume_artifact_id"))
        engine._context = ConversationContext(system_prompt=engine._compatibility_prompt())
        for item in engine._transcript[-8:]:
            if item.get("role") == "user":
                engine._context.add_user_message(str(item.get("text", "")))
            else:
                engine._context.add_assistant_message(str(item.get("text", "")))
        return engine

    def send_message(
        self,
        user_text: str,
        audio_bytes: Optional[bytes] = None,
        src_ext: str = "webm",
        client_turn_id: Optional[str] = None,
        metrics_override: Optional[dict[str, Any]] = None,
    ) -> dict:
        """Accept exactly one durably claimed answer and atomically persist it."""
        if not self._session_id or not self._blueprint:
            raise RuntimeError("Interview not started. Call start_session() first.")
        turn_id = (client_turn_id or "").strip()
        if not CLIENT_TURN_ID_PATTERN.fullmatch(turn_id):
            raise ValueError(
                "client_turn_id is required and must be 1-128 URL-safe identifier characters."
            )
        answer = str(user_text or "").strip()
        if not answer:
            raise ValueError("Candidate answer cannot be empty.")
        request_payload = audio_bytes if audio_bytes is not None else answer.encode("utf-8")
        request_hash = hashlib.sha256(request_payload).hexdigest()
        try:
            claim = self.persistence.claim_turn(
                self._session_id, turn_id, request_hash
            )
        except InterviewPersistenceError as exc:
            raise InterviewStateError(str(exc)) from exc
        if claim.is_replay:
            return dict(claim.replay_response or {})

        claim_token = str(claim.claim_token)
        try:
            self._reload_from_store()
            self._require_active()
            answer_round = self.current_phase
            answer_competency = self.current_competency
            self._transcript.append(self._entry(
                "user", answer, round_id=answer_round, competency=answer_competency
            ))
            self._accumulate_metrics(answer, audio_bytes, src_ext, metrics_override)
            self._usage["accepted_turns"] = int(self._usage.get("accepted_turns", 0)) + 1
            self._orchestrator["turn_count"] = int(self._orchestrator.get("turn_count", 0)) + 1
            self._orchestrator["round_turns"] = int(self._orchestrator.get("round_turns", 0)) + 1
            represented = list(self._orchestrator.get("represented_rounds", []))
            if answer_round not in represented:
                represented.append(answer_round)
            self._orchestrator["represented_rounds"] = represented

            with self.persistence.heartbeat(
                self._session_id,
                turn_id,
                "turn",
                claim_token,
            ):
                decision = self._evaluate_answer(answer, answer_competency)
            self._apply_evidence(answer_competency, decision)
            decision_observed = any(
                update.get("competency") == answer_competency
                and update.get("status") == "OBSERVED"
                for update in decision.get("evidence_updates", [])
            )
            if decision_observed:
                observed_rounds = list(self._orchestrator.get("observed_rounds", []))
                if answer_round not in observed_rounds:
                    observed_rounds.append(answer_round)
                self._orchestrator["observed_rounds"] = observed_rounds
            actual_action = self._transition(decision)
            question = str(decision.get("spoken_question", "")).strip()
            if self._orchestrator.get("blueprint_complete"):
                question = "That completes the planned interview. End the session when you are ready for your report."
            elif (
                decision.get("recommended_action") != actual_action
                or not self._question_allowed(question, answer_round)
            ):
                question = self._fallback_question(actual_action)

            self._difficulty = int(self._orchestrator["current_difficulty"])
            self._current_phase_index = int(self._orchestrator["round_index"])
            self._turns_in_phase = int(self._orchestrator["round_turns"])
            self._transcript.append(self._entry("assistant", question))
            if self._context:
                self._context.add_user_message(answer)
                self._context.add_assistant_message(question)

            response = {
                "user_text": answer,
                "response_text": question,
                "phase": self.current_phase,
                "round": self.current_phase,
                "competency": self.current_competency,
                "turn_count": int(self._orchestrator["turn_count"]),
                "difficulty": self._difficulty,
                "recommended_action": actual_action,
                "answer_summary": decision.get("answer_summary", ""),
                "is_closing": bool(self._orchestrator.get("blueprint_complete", False)),
            }
            self.persistence.complete_turn(
                self._session_id,
                turn_id,
                request_hash,
                claim,
                self._state_data(),
                self._transcript[-2:],
                response,
            )
            return response
        except Exception:
            self.persistence.release_turn(
                self._session_id, turn_id, claim_token
            )
            raise

    def get_state(self) -> dict[str, Any]:
        try:
            snapshot = self.persistence.load(self._session_id or "")
        except InterviewPersistenceError as exc:
            raise InterviewStateError(str(exc)) from exc
        return {
            "session_id": self._session_id,
            "status": snapshot.status,
            "config": self._config,
            "blueprint": self._blueprint.to_dict() if self._blueprint else {},
            "orchestrator": self._orchestrator,
            "evidence": self._evidence,
            "usage": self._usage,
            "metrics": self._finalized_metrics().to_dict(),
            "transcript": self._transcript,
        }

    def get_public_state(self) -> dict[str, Any]:
        """Return only recovery fields safe for the capability holder."""
        try:
            snapshot = self.persistence.load(self._session_id or "")
        except InterviewPersistenceError as exc:
            raise InterviewStateError(str(exc)) from exc
        round_ = self._current_round
        round_index = int(self._orchestrator.get("round_index", 0))
        total_rounds = len(self._blueprint.rounds) if self._blueprint else 0
        return {
            "session_id": self._session_id,
            "status": snapshot.status,
            "current_round": self.current_phase,
            "current_round_label": round_.label if round_ else "Closing",
            "current_competency": self.current_competency,
            "turn_count": int(self._orchestrator.get("turn_count", 0)),
            "difficulty": int(self._orchestrator.get("current_difficulty", self._difficulty)),
            "is_closing": bool(self._orchestrator.get("blueprint_complete", False)),
            "blueprint_progress": {
                "current_round_number": min(round_index + 1, total_rounds) if total_rounds else 0,
                "total_rounds": total_rounds,
                "completed_rounds": min(round_index, total_rounds),
                "turns_used": int(self._orchestrator.get("turn_count", 0)),
                "total_turn_budget": self._blueprint.total_turn_budget if self._blueprint else 0,
            },
            "transcript": [
                {
                    key: item.get(key)
                    for key in ("role", "text", "timestamp", "round")
                }
                for item in self._transcript
            ],
        }

    def get_transcript(self) -> list[dict[str, Any]]:
        return list(self._transcript)

    def end(self) -> dict[str, Any]:
        """Score once and atomically reconcile every durable finalization effect."""
        if not self._session_id:
            raise InterviewStateError("Interview not started.")
        try:
            snapshot = self.persistence.load(self._session_id)
        except InterviewPersistenceError as exc:
            raise InterviewStateError(str(exc)) from exc
        if snapshot.status == "abandoned":
            raise InterviewStateError("An abandoned interview cannot be completed.")
        if snapshot.status == "completed" and snapshot.report:
            return dict(snapshot.report)

        metrics = self._finalized_metrics()
        self._validate_completion(metrics)
        try:
            claim = self.persistence.claim_finalization(self._session_id)
        except InterviewPersistenceError as exc:
            raise InterviewStateError(str(exc)) from exc
        if claim.is_replay:
            return dict(claim.replay_response or {})

        claim_token = str(claim.claim_token)
        try:
            self._reload_from_store()
            metrics = self._finalized_metrics()
            self._validate_completion(metrics)
            snapshot = self.persistence.load(self._session_id)
            if snapshot.report:
                payload = {**snapshot.report, "metrics": metrics.to_dict()}
            elif snapshot.data.get("existing_report"):
                payload = {
                    **dict(snapshot.data["existing_report"]),
                    "metrics": metrics.to_dict(),
                }
            elif snapshot.data.get("finalization_payload"):
                payload = dict(snapshot.data["finalization_payload"])
            else:
                self._usage["scoring_llm_calls"] = int(self._usage.get("scoring_llm_calls", 0)) + 1
                with self.persistence.heartbeat(
                    self._session_id,
                    "finalize",
                    "finalize",
                    claim_token,
                ):
                    score = StrictScorer(
                        self.persistence.scorer_db, self.llm
                    ).score_adaptive_interview(
                        session_id=self._session_id,
                        blueprint_summary=self._blueprint_summary(),
                        transcript_text=self._transcript_text(),
                        candidate_text=self._candidate_text(),
                        evidence_summary=json.dumps(self._evidence, separators=(",", ":"))[:5000],
                        metrics_block=metrics.summary_for_prompt(),
                        metrics=metrics.to_dict(),
                        persist=False,
                    )
                payload = {
                    "session_id": self._session_id,
                    "mode": "interview",
                    "overall_score": score.overall_score,
                    "category_scores": score.category_scores,
                    "top_actions": score.top_actions,
                    "strengths": score.strengths,
                    "confidence_note": score.confidence_note,
                    "summary": score.summary,
                    "metrics": score.metrics,
                }
                checkpoint_data = self._state_data()
                checkpoint_data["finalization_status"] = "processing"
                checkpoint_data["finalization_payload"] = payload
                self.persistence.checkpoint_finalization(
                    self._session_id, claim, checkpoint_data
                )
            final_data = self._state_data()
            final_data["finalization_payload"] = payload
            if isinstance(self.persistence, SQLInterviewPersistence):
                return finalize_interview(
                    self.db,
                    session_id=int(self._session_id),
                    claim_token=claim_token,
                    payload=payload,
                    usage=self._usage,
                    metrics=metrics.to_dict(),
                    transcript=self._transcript,
                )
            return self.persistence.finalize(
                self._session_id, claim, final_data, payload
            )
        except Exception:
            self.persistence.release_finalization(self._session_id, claim_token)
            raise

    def end_session(self) -> dict[str, Any]:
        """Compatibility alias for the strict adaptive completion path."""
        return self.end()

    def abandon(self) -> dict[str, Any]:
        if not self._session_id:
            raise InterviewStateError("Interview not started.")
        try:
            return self.persistence.abandon(
                self._session_id, self._state_data(), self._transcript
            )
        except InterviewPersistenceError as exc:
            raise InterviewStateError(str(exc)) from exc

    def _evaluate_answer(self, answer: str, competency: str) -> dict[str, Any]:
        prompt = DECISION_PROMPT.format(
            setup=json.dumps({k: v for k, v in self._config.items() if k != "job_description"}, separators=(",", ":")),
            round_context=f"{self.current_phase}: {self._current_round.label if self._current_round else ''}",
            competency=competency,
            difficulty=self._orchestrator.get("current_difficulty", self._difficulty),
            probes=self._orchestrator.get("probes_used", 0),
            max_probes=self._current_round.max_probes if self._current_round else 0,
            evidence=json.dumps(self._evidence.get(competency, {}), separators=(",", ":")),
            recent_context=self._compact_context(),
            answer=answer[:4000],
            resume_context=self._resume_context[:1800] or "(not supplied)",
            job_description=str(self._config.get("job_description") or "")[:1800] or "(not supplied)",
        )
        self._usage["application_llm_calls"] = int(self._usage.get("application_llm_calls", 0)) + 1
        try:
            raw = self.llm.single_prompt(
                prompt=prompt,
                system_prompt="Return one validated Mulaqat interview decision as JSON only.",
                max_tokens=650,
                temperature=0.2,
            )
            decision = self._parse_decision(raw, competency)
            if decision:
                return decision
        except Exception:
            pass
        self._usage["fallback_count"] = int(self._usage.get("fallback_count", 0)) + 1
        return self._deterministic_decision(answer, competency)

    @staticmethod
    def _parse_decision(raw: Any, competency: str) -> dict[str, Any]:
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
            data = json.loads(text.strip())
        except (json.JSONDecodeError, TypeError):
            return {}
        if not isinstance(data, dict):
            return {}
        required = {"answer_summary", "evidence_updates", "recommended_action", "difficulty_signal", "spoken_question"}
        if not required.issubset(data):
            return {}
        if data.get("recommended_action") not in VALID_ACTIONS or data.get("difficulty_signal") not in {"lower", "steady", "raise"}:
            return {}
        updates = data.get("evidence_updates")
        if not isinstance(updates, list) or not updates:
            return {}
        clean_updates = []
        for update in updates[:3]:
            if not isinstance(update, dict) or update.get("competency") != competency:
                continue
            status = str(update.get("status", "")).upper()
            if status not in EVIDENCE_STATUSES:
                continue
            clean_updates.append({
                "competency": competency,
                "status": status,
                "note": str(update.get("note", ""))[:500],
            })
        if not clean_updates or not InterviewEngine._valid_question(str(data.get("spoken_question", ""))):
            return {}
        return {
            "answer_summary": str(data.get("answer_summary", ""))[:500],
            "evidence_updates": clean_updates,
            "recommended_action": data["recommended_action"],
            "difficulty_signal": data["difficulty_signal"],
            "spoken_question": str(data["spoken_question"]).strip()[:500],
        }

    def _deterministic_decision(self, answer: str, competency: str) -> dict[str, Any]:
        words = len(re.findall(r"[A-Za-z']+", answer))
        status = "OBSERVED" if words >= 45 else ("INFERRED" if words >= 12 else "UNKNOWN")
        action = "advance" if status == "OBSERVED" else "probe"
        return {
            "answer_summary": f"Candidate provided a {words}-word response about {competency.replace('_', ' ')}.",
            "evidence_updates": [{
                "competency": competency,
                "status": status,
                "note": "Fallback classification based on answer substance; no claims were invented.",
            }],
            "recommended_action": action,
            "difficulty_signal": "steady",
            "spoken_question": self._fallback_question(action),
        }

    def _apply_evidence(self, competency: str, decision: dict[str, Any]) -> None:
        record = dict(self._evidence.get(competency, {"status": "UNKNOWN", "notes": [], "turns": 0}))
        ranking = {"UNKNOWN": 0, "INFERRED": 1, "OBSERVED": 2}
        for update in decision.get("evidence_updates", []):
            new_status = update["status"]
            if ranking[new_status] >= ranking.get(record.get("status", "UNKNOWN"), 0):
                record["status"] = new_status
            note = str(update.get("note", "")).strip()
            notes = list(record.get("notes", []))
            if note:
                notes.append(note)
            record["notes"] = notes[-4:]
        record["turns"] = int(record.get("turns", 0)) + 1
        self._evidence[competency] = record

    def _transition(self, decision: dict[str, Any]) -> str:
        signal = decision.get("difficulty_signal")
        difficulty = int(self._orchestrator.get("current_difficulty", self._difficulty))
        if signal == "raise":
            difficulty = min(5, difficulty + 1)
        elif signal == "lower":
            difficulty = max(1, difficulty - 1)
        self._orchestrator["current_difficulty"] = difficulty

        round_ = self._current_round
        competency = self.current_competency
        probes = int(self._orchestrator.get("probes_used", 0))
        evidence_enough = self._evidence.get(competency, {}).get("status") == "OBSERVED"
        time_pressure = (
            int(self._orchestrator.get("round_turns", 0)) >= (round_.turn_budget if round_ else 1)
            or int(self._orchestrator.get("turn_count", 0)) >= (self._blueprint.total_turn_budget if self._blueprint else 1)
        )
        probe_cap = probes >= (round_.max_probes if round_ else 0)

        should_advance = evidence_enough or probe_cap or time_pressure
        if not should_advance:
            self._orchestrator["probes_used"] = probes + 1
            return "challenge" if decision.get("recommended_action") == "challenge" else "probe"

        if round_ and int(self._orchestrator.get("competency_index", 0)) < len(round_.objectives) - 1 and not time_pressure:
            self._orchestrator["competency_index"] = int(self._orchestrator.get("competency_index", 0)) + 1
            self._orchestrator["probes_used"] = 0
            return "advance"

        if self._blueprint and int(self._orchestrator.get("round_index", 0)) < len(self._blueprint.rounds) - 1:
            self._orchestrator["round_index"] = int(self._orchestrator.get("round_index", 0)) + 1
            self._orchestrator["competency_index"] = 0
            self._orchestrator["probes_used"] = 0
            self._orchestrator["round_turns"] = 0
            return "advance"

        self._orchestrator["blueprint_complete"] = True
        return "advance"

    def _opening_question(self) -> str:
        round_ = self._current_round
        target = self._config["target_role"]
        if round_ and round_.id == "system_design":
            return f"Welcome. We’ll do a spoken system-design discussion for the {target} role—no coding. First, how would you clarify the requirements before proposing a design?"
        prompts = {
            "recruiter_screen": f"Welcome. To begin, what interests you about the {target} role, and which part of your background is most relevant?",
            "behavioral": "Welcome. Tell me about a time you took ownership of a difficult outcome; what did you personally do?",
            "technical_depth": f"Welcome. Which technical decision best demonstrates your readiness for the {target} role, and what trade-off did you make?",
            "hiring_manager": "Welcome. Describe the highest-impact outcome you owned and how you measured its success.",
        }
        return prompts.get(round_.id if round_ else "", "Welcome. Please walk me through the experience most relevant to this role.")

    def _fallback_question(self, action: str) -> str:
        competency = self.current_competency.replace("_", " ")
        if self._orchestrator.get("blueprint_complete"):
            return "We have covered the planned interview. What final point best demonstrates your fit for this role?"
        if action == "probe":
            return f"Can you give one concrete example that demonstrates {competency}, including your specific action and measurable result?"
        if action == "challenge":
            return "What assumption in that answer is most uncertain, and how would you test it in practice?"
        if self.current_phase == "system_design":
            return f"For {competency}, how would you explain your approach aloud, including the main trade-offs and without writing code?"
        return f"As we move to {competency}, what specific experience best demonstrates it?"

    @staticmethod
    def _valid_question(question: str) -> bool:
        cleaned = question.strip()
        return 8 <= len(cleaned) <= 500 and "?" in cleaned

    @classmethod
    def _question_allowed(cls, question: str, round_id: str) -> bool:
        if not cls._valid_question(question):
            return False
        if round_id == "system_design" and re.search(
            r"\b(code|coding|implement|implementation|function|pseudocode)\b",
            question,
            flags=re.IGNORECASE,
        ):
            return False
        return True

    def _entry(
        self, role: str, text: str, round_id: Optional[str] = None, competency: Optional[str] = None
    ) -> dict[str, Any]:
        phase = round_id or self.current_phase
        return {
            "role": role,
            "text": text,
            "timestamp": datetime.utcnow().isoformat(),
            "phase": phase,
            "round": phase,
            "competency": competency or self.current_competency,
        }

    def _accumulate_metrics(
        self,
        text: str,
        audio_bytes: Optional[bytes],
        src_ext: str,
        override: Optional[dict[str, Any]],
    ) -> None:
        seg = self._metrics_from_dict(override) if override is not None else analyze_audio(audio_bytes or b"", text, src_ext=src_ext)
        self._agg.duration_seconds += seg.duration_seconds
        # Candidate word count must come from accepted STT text, not a caller's metric claim.
        self._agg.word_count += len(re.findall(r"[A-Za-z']+", text))
        self._agg.filler_count += seg.filler_count
        self._agg.hedging_count += seg.hedging_count
        self._agg.stumble_count += seg.stumble_count
        self._agg.long_pause_count += seg.long_pause_count
        self._agg.total_pause_seconds += seg.total_pause_seconds
        self._agg.filler_words_found = sorted(set(self._agg.filler_words_found) | set(seg.filler_words_found))
        self._agg.likely_mispronounced = list(dict.fromkeys(self._agg.likely_mispronounced + seg.likely_mispronounced))[:12]

    def _finalized_metrics(self) -> SpeechMetrics:
        metrics = self._metrics_from_dict(self._agg.to_dict())
        duration = metrics.duration_seconds
        if duration >= 1 and metrics.word_count:
            metrics.words_per_minute = round(metrics.word_count / (duration / 60), 1)
            metrics.filler_rate_per_min = round(metrics.filler_count / (duration / 60), 1)
            metrics.speaking_ratio = round(max(0.0, duration - metrics.total_pause_seconds) / duration, 2)
        elif metrics.word_count and metrics.words_per_minute == 0:
            metrics.words_per_minute = 140.0
        metrics.pace_verdict = _pace_verdict(metrics.words_per_minute)
        return metrics

    @staticmethod
    def _metrics_from_dict(data: Optional[dict[str, Any]]) -> SpeechMetrics:
        source = data or {}
        allowed = SpeechMetrics.__dataclass_fields__.keys()
        return SpeechMetrics(**{key: source[key] for key in allowed if key in source})

    def _validate_completion(self, metrics: SpeechMetrics) -> None:
        words = len(re.findall(r"[A-Za-z']+", self._candidate_text()))
        if words < 220 or metrics.duration_seconds < 180:
            raise ValueError(
                "A completed Mulaqat interview requires at least 220 candidate words and 180 seconds of measured candidate audio. No report was saved."
            )
        observed = {key for key, value in self._evidence.items() if value.get("status") == "OBSERVED"}
        if self._blueprint and len(self._blueprint.rounds) == 1 and len(observed) < 2:
            raise ValueError("At least two competencies need sufficient observed evidence before scoring. No report was saved.")
        if self._blueprint and self._blueprint.interview_type == "full":
            represented = set(self._orchestrator.get("represented_rounds", []))
            required = {round_.id for round_ in self._blueprint.rounds}
            if not required.issubset(represented):
                raise ValueError("Every blueprint round must contain a candidate answer before a full interview can be scored. No report was saved.")
            observed_rounds = set(self._orchestrator.get("observed_rounds", []))
            if not required.issubset(observed_rounds):
                raise ValueError("Every blueprint round needs sufficient observed evidence before a full interview can be scored. No report was saved.")

    def _reload_from_store(self) -> None:
        """Refresh this engine after waiting for a durable operation lease."""
        fresh = InterviewEngine.rehydrate_with_persistence(
            self.persistence, self._session_id or "", llm=self.llm
        )
        for name in (
            "_config", "_blueprint", "_orchestrator", "_evidence", "_usage",
            "_turn_responses", "_access_token_hash", "_finalization_status",
            "_finalization_payload", "_transcript", "_agg", "_resume_context", "_context",
            "_difficulty", "_current_phase_index", "_turns_in_phase",
        ):
            setattr(self, name, getattr(fresh, name))

    def _state_data(self) -> dict[str, Any]:
        return {
            "schema_version": STATE_SCHEMA_VERSION,
            "access_token_hash": self._access_token_hash,
            "config": self._config,
            "blueprint": self._blueprint.to_dict() if self._blueprint else {},
            "orchestrator_state": self._orchestrator,
            "evidence": self._evidence,
            "usage": self._usage,
            "turn_responses": self._turn_responses,
            "metrics": self._agg.to_dict(),
            "finalization_status": self._finalization_status,
            "finalization_payload": self._finalization_payload,
            "transcript": self._transcript,
        }

    def _require_active(self) -> None:
        if not self._session_id or not self._blueprint:
            raise RuntimeError("Interview not started. Call start_session() first.")
        try:
            status = self.persistence.load(self._session_id).status
        except InterviewPersistenceError as exc:
            raise InterviewStateError(str(exc)) from exc
        if status != "active":
            raise InterviewStateError("Interview is not active.")
        if self._orchestrator.get("blueprint_complete"):
            raise InterviewStateError("The planned interview is complete; end the session to generate the report.")

    def _load_resume_context(self, artifact_id: Any) -> str:
        return self.persistence.resume_context(artifact_id)

    def _compact_context(self) -> str:
        return "\n".join(
            f"{'CANDIDATE' if item.get('role') == 'user' else 'INTERVIEWER'}: {str(item.get('text', ''))[:700]}"
            for item in self._transcript[-4:]
        )[:2800]

    def _candidate_text(self) -> str:
        return "\n".join(str(item.get("text", "")) for item in self._transcript if item.get("role") == "user")

    def _transcript_text(self) -> str:
        return "\n".join(
            f"{'CANDIDATE' if item.get('role') == 'user' else 'INTERVIEWER'}: {item.get('text', '')}"
            for item in self._transcript
        )

    def _blueprint_summary(self) -> str:
        return json.dumps(self._blueprint.to_dict() if self._blueprint else {}, separators=(",", ":"))[:8000]

    def _compatibility_prompt(self) -> str:
        profile = self.persistence.profile_context()
        return (
            f"Mulaqat interview for {self._config.get('target_role', profile.get('target_role') or 'Software Engineer')}. "
            f"Candidate: {profile.get('name') or 'Candidate'}. Education: {profile.get('education') or 'Not specified'}. "
            f"Weaknesses: {', '.join(profile.get('interview_weaknesses') or []) or 'None identified'}."
        )

    def _report_payload(self, report, metrics: dict[str, Any]) -> dict[str, Any]:
        return {
            "session_id": self._session_id,
            "mode": report.mode,
            "overall_score": report.overall_score,
            "category_scores": report.category_scores,
            "top_actions": report.top_actions,
            "strengths": report.strengths,
            "confidence_note": report.confidence_note,
            "summary": report.summary,
            "metrics": metrics,
        }
