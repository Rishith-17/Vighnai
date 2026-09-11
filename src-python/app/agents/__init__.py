"""
Multi-Agent Orchestration System.

Architecture:
- Orchestrator: Manages agent lifecycle and session flow
- Planner: Analyzes profile and generates session plans with hidden objectives
- Characters: Multiple persona templates (interviewer, waiter, colleague, etc.)
- Scenarios: Situation-based learning with escalation triggers
- Evaluator: Silent real-time evaluation of every user message
- CoachIntervention: Mid-session corrections and coaching pauses
"""

from app.agents.orchestrator import Orchestrator, SessionPhase
from app.agents.planner import PlannerAgent, SessionPlan
from app.agents.characters import CharacterAgent, CharacterTemplate
from app.agents.scenarios import ScenarioEngine, Scenario
from app.agents.evaluator import EvaluatorAgent, EvaluationResult
from app.agents.coach_intervention import CoachInterventionAgent, InterventionDecision

__all__ = [
    "Orchestrator",
    "SessionPhase",
    "PlannerAgent",
    "SessionPlan",
    "CharacterAgent",
    "CharacterTemplate",
    "ScenarioEngine",
    "Scenario",
    "EvaluatorAgent",
    "EvaluationResult",
    "CoachInterventionAgent",
    "InterventionDecision",
]
