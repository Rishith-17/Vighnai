"""
Orchestrator Agent.

The central controller that manages the multi-agent session lifecycle:
1. Activates Planner to generate a session plan
2. Selects and activates the appropriate Character
3. Runs the Evaluator silently on every user turn
4. Decides when to trigger Coach Intervention
5. Can switch characters mid-session (escalation)
6. Wraps up session and triggers memory/feedback pipeline

State Machine:
  idle → planning → active → (coaching) → active → ... → wrapping_up → complete
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Optional
from dataclasses import dataclass, field

from sqlalchemy.orm import Session as DBSession

from app.llm_client import LLMClient
from app.repositories import ProfileRepository, SessionRepository
from app.agents.planner import PlannerAgent, SessionPlan
from app.agents.characters import CharacterAgent
from app.agents.scenarios import ScenarioEngine, Scenario
from app.agents.evaluator import EvaluatorAgent, EvaluationResult
from app.agents.coach_intervention import CoachInterventionAgent, InterventionDecision


class SessionPhase(str, enum.Enum):
    """Current phase of the orchestrated session."""
    IDLE = "idle"
    PLANNING = "planning"
    ACTIVE = "active"
    COACHING = "coaching"
    ESCALATING = "escalating"
    WRAPPING_UP = "wrapping_up"
    COMPLETE = "complete"


@dataclass
class OrchestratorState:
    """Internal state tracking for the orchestrator."""
    session_id: Optional[int] = None
    phase: SessionPhase = SessionPhase.IDLE
    plan: Optional[SessionPlan] = None
    scenario: Optional[Scenario] = None
    turn_count: int = 0
    evaluations: list[EvaluationResult] = field(default_factory=list)
    interventions_used: int = 0
    max_interventions: int = 3  # Don't over-interrupt
    objectives_met: list[str] = field(default_factory=list)
    transcript: list[dict] = field(default_factory=list)
    started_at: Optional[datetime] = None
    character_switches: int = 0


class Orchestrator:
    """
    Multi-agent session orchestrator.

    Coordinates Planner, Character, Evaluator, and Coach agents
    to deliver adaptive, scenario-based learning sessions.
    """

    def __init__(self, db: DBSession, llm: Optional[LLMClient] = None):
        self.db = db
        self.llm = llm or LLMClient()
        self._state = OrchestratorState()

        # Sub-agents
        self._planner = PlannerAgent(db, self.llm)
        self._character: Optional[CharacterAgent] = None
        self._evaluator = EvaluatorAgent(self.llm)
        self._coach = CoachInterventionAgent(self.llm)
        self._scenario_engine = ScenarioEngine(db)

    @property
    def phase(self) -> SessionPhase:
        return self._state.phase

    @property
    def session_id(self) -> Optional[int]:
        return self._state.session_id

    def start_session(self) -> dict:
        """
        Start a new orchestrated session.

        Flow:
        1. Planner analyzes profile and generates plan
        2. Scenario engine picks/creates scenario from plan
        3. Character agent is initialized with persona
        4. Opening message is generated

        Returns:
            dict with session_id, opening_message, character info, scenario hint
        """
        self._state.phase = SessionPhase.PLANNING
        self._state.started_at = datetime.utcnow()

        # Step 1: Planner generates session plan
        plan = self._planner.generate_plan()
        self._state.plan = plan

        # Step 2: Get scenario from plan
        scenario = self._scenario_engine.get_scenario(
            scenario_type=plan.scenario_type,
            difficulty=plan.difficulty,
            objectives=plan.hidden_objectives,
        )
        self._state.scenario = scenario

        # Step 3: Create DB session
        session = SessionRepository.create(
            self.db,
            session_type="orchestrated",
            topic=scenario.title,
            difficulty_level=plan.difficulty,
        )
        self._state.session_id = session.id

        # Step 4: Initialize character agent
        self._character = CharacterAgent(
            llm=self.llm,
            character_type=plan.character_type,
            scenario=scenario,
            plan=plan,
        )

        # Step 5: Get opening message from character
        self._state.phase = SessionPhase.ACTIVE
        opening = self._character.generate_opening()

        self._state.transcript.append({
            "role": "assistant",
            "text": opening,
            "character": plan.character_type,
            "timestamp": datetime.utcnow().isoformat(),
        })

        return {
            "session_id": self._state.session_id,
            "opening_message": opening,
            "character": {
                "type": plan.character_type,
                "name": self._character.name,
                "description": self._character.description,
            },
            "scenario_hint": scenario.user_visible_context,
            "difficulty": plan.difficulty,
        }

    def process_message(self, user_text: str) -> dict:
        """
        Process a user message through the multi-agent pipeline.

        Flow:
        1. Record user message
        2. Evaluator silently analyzes the message
        3. Check if coach intervention needed
        4. If coaching: return coach message instead of character
        5. If not: character responds naturally
        6. Check for escalation triggers
        7. Return response with metadata

        Returns:
            dict with response_text, speaker (character or coach),
            evaluation hints, and state info
        """
        if self._state.phase == SessionPhase.COMPLETE:
            return {"error": "Session already complete", "response_text": ""}

        if not self._character:
            return {"error": "Session not started", "response_text": ""}

        self._state.turn_count += 1

        # Record user message
        self._state.transcript.append({
            "role": "user",
            "text": user_text,
            "timestamp": datetime.utcnow().isoformat(),
        })

        # Step 1: Evaluator analyzes silently
        evaluation = self._evaluator.evaluate_turn(
            user_text=user_text,
            objectives=self._state.plan.hidden_objectives if self._state.plan else [],
            transcript=self._state.transcript,
            scenario=self._state.scenario,
        )
        self._state.evaluations.append(evaluation)

        # Track met objectives
        for obj in evaluation.objectives_met:
            if obj not in self._state.objectives_met:
                self._state.objectives_met.append(obj)

        # Step 2: Check if coach should intervene
        should_coach = self._should_intervene(evaluation)

        if should_coach:
            return self._do_coaching_intervention(evaluation, user_text)

        # Step 3: Check for escalation (character switch)
        should_escalate = self._should_escalate(evaluation)

        if should_escalate:
            self._do_escalation()

        # Step 4: Character responds
        response = self._character.respond(user_text, evaluation)

        self._state.transcript.append({
            "role": "assistant",
            "text": response,
            "character": self._character.character_type,
            "timestamp": datetime.utcnow().isoformat(),
        })

        # Step 5: Check if session should end
        if self._should_end_session():
            return self._wrap_up(response)

        return {
            "response_text": response,
            "speaker": "character",
            "character_name": self._character.name,
            "turn_count": self._state.turn_count,
            "phase": self._state.phase.value,
            "objectives_progress": len(self._state.objectives_met),
            "total_objectives": len(self._state.plan.hidden_objectives) if self._state.plan else 0,
        }

    def end_session(self) -> dict:
        """
        Manually end the session and produce final report.

        Returns summary with evaluation, objectives met, and recommendations.
        """
        self._state.phase = SessionPhase.WRAPPING_UP

        # Save transcript
        if self._state.session_id:
            SessionRepository.complete(
                self.db, self._state.session_id, self._state.transcript
            )

        # Produce session report
        report = self._generate_report()

        self._state.phase = SessionPhase.COMPLETE

        return report

    def _should_intervene(self, evaluation: EvaluationResult) -> bool:
        """Decide if the coach should step in."""
        # Don't over-intervene
        if self._state.interventions_used >= self._state.max_interventions:
            return False

        # Don't intervene in first 2 turns (let them warm up)
        if self._state.turn_count < 3:
            return False

        # Currently in coaching phase already
        if self._state.phase == SessionPhase.COACHING:
            return False

        # Use coach intervention agent's decision
        decision = self._coach.should_intervene(
            evaluation=evaluation,
            turn_count=self._state.turn_count,
            interventions_so_far=self._state.interventions_used,
            transcript=self._state.transcript,
        )

        return decision.should_intervene

    def _do_coaching_intervention(self, evaluation: EvaluationResult, user_text: str) -> dict:
        """Execute a coaching pause."""
        self._state.phase = SessionPhase.COACHING
        self._state.interventions_used += 1

        # Get coaching message
        coaching_message = self._coach.generate_intervention(
            evaluation=evaluation,
            user_text=user_text,
            transcript=self._state.transcript,
        )

        self._state.transcript.append({
            "role": "coach",
            "text": coaching_message,
            "timestamp": datetime.utcnow().isoformat(),
        })

        # Return to active after coaching
        self._state.phase = SessionPhase.ACTIVE

        return {
            "response_text": coaching_message,
            "speaker": "coach",
            "character_name": "Coach",
            "turn_count": self._state.turn_count,
            "phase": "coaching",
            "coaching_type": "correction",
            "objectives_progress": len(self._state.objectives_met),
            "total_objectives": len(self._state.plan.hidden_objectives) if self._state.plan else 0,
        }

    def _should_escalate(self, evaluation: EvaluationResult) -> bool:
        """Decide if we should switch to a harder character variant."""
        if not self._state.plan:
            return False

        # Only escalate once per session
        if self._state.character_switches >= 1:
            return False

        # Escalate after ~5 turns if user is doing well
        if self._state.turn_count >= 5 and evaluation.confidence_score >= 7.0:
            return True

        # Escalate if most objectives are already met
        if self._state.plan.hidden_objectives:
            ratio = len(self._state.objectives_met) / len(self._state.plan.hidden_objectives)
            if ratio >= 0.6 and self._state.turn_count >= 4:
                return True

        return False

    def _do_escalation(self):
        """Switch to a harder character or add complexity."""
        self._state.phase = SessionPhase.ESCALATING
        self._state.character_switches += 1

        if self._character and self._state.scenario:
            self._character.escalate(self._state.scenario)

        self._state.phase = SessionPhase.ACTIVE

    def _should_end_session(self) -> bool:
        """Decide if the session should naturally conclude."""
        # End after max turns
        if self._state.turn_count >= 15:
            return True

        # End if all objectives are met and enough turns
        if self._state.plan and self._state.plan.hidden_objectives:
            all_met = len(self._state.objectives_met) >= len(self._state.plan.hidden_objectives)
            if all_met and self._state.turn_count >= 8:
                return True

        return False

    def _wrap_up(self, last_response: str) -> dict:
        """Wrap up the session with a natural ending."""
        self._state.phase = SessionPhase.WRAPPING_UP

        # Save to DB
        if self._state.session_id:
            SessionRepository.complete(
                self.db, self._state.session_id, self._state.transcript
            )

        report = self._generate_report()
        report["response_text"] = last_response
        report["session_ending"] = True

        self._state.phase = SessionPhase.COMPLETE
        return report

    def _generate_report(self) -> dict:
        """Generate the final session report."""
        total_objectives = len(self._state.plan.hidden_objectives) if self._state.plan else 0
        met_objectives = len(self._state.objectives_met)

        # Aggregate evaluation scores
        scores = [e.confidence_score for e in self._state.evaluations if e.confidence_score > 0]
        avg_score = sum(scores) / len(scores) if scores else 5.0

        # Collect all mistakes
        all_mistakes = []
        for ev in self._state.evaluations:
            all_mistakes.extend(ev.mistakes)

        # Collect missed opportunities
        all_missed = []
        for ev in self._state.evaluations:
            all_missed.extend(ev.missed_opportunities)

        return {
            "session_id": self._state.session_id,
            "turn_count": self._state.turn_count,
            "objectives_met": self._state.objectives_met,
            "objectives_total": total_objectives,
            "objectives_ratio": met_objectives / total_objectives if total_objectives > 0 else 0,
            "average_score": round(avg_score, 1),
            "interventions_used": self._state.interventions_used,
            "character_switches": self._state.character_switches,
            "mistakes": all_mistakes[:10],  # Top 10
            "missed_opportunities": all_missed[:5],
            "transcript": self._state.transcript,
            "scenario": self._state.scenario.title if self._state.scenario else "",
            "phase": self._state.phase.value,
        }
