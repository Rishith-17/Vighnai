"""
Planner Agent.

Runs at the start of every session to decide:
- What scenario to use
- Which character to activate
- What hidden objectives the user must hit
- What difficulty level
- What success criteria to evaluate against

The user never sees the plan directly — only the orchestrator and evaluator use it.
"""

import json
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy.orm import Session as DBSession

from app.llm_client import LLMClient
from app.repositories import (
    ProfileRepository,
    SessionRepository,
    SummaryRepository,
    SkillScoreRepository,
    MistakeRepository,
    CoachingMemoryRepository,
)


@dataclass
class SessionPlan:
    """The planner's output: a complete session blueprint."""

    # What kind of scenario
    scenario_type: str  # restaurant, interview, meeting, networking, complaint, etc.
    character_type: str  # waiter, interviewer, colleague, client, debate_partner, etc.

    # Hidden objectives (user doesn't see these)
    hidden_objectives: list[str] = field(default_factory=list)
    # e.g. ["Use 'Could I have...' for requests", "Ask at least one indirect question"]

    # Success criteria for the evaluator
    success_criteria: list[str] = field(default_factory=list)

    # Session parameters
    difficulty: int = 3  # 1-5
    target_skills: list[str] = field(default_factory=list)
    # e.g. ["polite_requests", "indirect_questions", "hedging"]

    # Escalation plan
    escalation_trigger: str = ""  # When to make it harder
    escalation_character: str = ""  # Switch to this character on escalation

    # Context for the character
    situation_brief: str = ""  # Brief description for the character agent
    user_weakness_focus: str = ""  # Main weakness this session targets

    # Planning reasoning (for debugging)
    reasoning: str = ""


PLANNER_PROMPT = """You are a session planner for an English language coaching system.

Your job: Analyze the user's profile, recent sessions, and weaknesses to design the BEST possible practice session for them RIGHT NOW.

USER PROFILE:
- Name: {name}
- English level: {english_level}
- Career goal: {career_goal}
- Target role: {target_role}
- Interests: {interests}
- Known weaknesses: {weaknesses}
- Filler words: {filler_words}
- Speaking habits: {speaking_habits}

RECENT SESSION HISTORY:
{recent_sessions}

RECURRING MISTAKES:
{recurring_mistakes}

SKILL SCORES:
{skill_scores}

COACHING OBSERVATIONS:
{coaching_observations}

SCENARIOS ALREADY COMPLETED:
{completed_scenarios}

RULES:
1. NEVER repeat the exact same scenario the user has already done.
2. Target their WEAKEST skill area or recurring mistakes.
3. Hidden objectives should force the user to practice specific language patterns.
4. Difficulty should match their level (increase if they've been scoring well).
5. The scenario should feel NATURAL, not like a language exercise.
6. Pick a character that creates the right dynamic for the target skill.
7. Include an escalation plan to challenge them mid-session if they're doing well.

AVAILABLE SCENARIO TYPES:
- restaurant: Ordering food, making requests, handling problems with an order
- job_interview: Mock interview with behavioral/technical questions
- meeting: Team meeting, presenting ideas, disagreeing professionally
- networking: Conference small talk, introducing yourself, showing interest
- complaint: Complaining about a product/service politely but firmly
- directions: Helping someone find a place, explaining routes
- negotiation: Salary discussion, project scope, deadlines
- presentation_qa: Answering audience questions after a presentation
- casual_chat: Friendly conversation with a colleague/neighbor
- debate: Structured disagreement on a topic
- client_call: Professional call with a client about a project
- shopping: Asking for help, comparing options, making decisions

AVAILABLE CHARACTER TYPES:
- friendly_colleague: Warm, chatty, asks personal questions
- strict_interviewer: Professional, probing, slightly challenging
- waiter: Polite service worker, handles requests and problems
- difficult_customer: Demanding, impatient, needs careful handling
- debate_partner: Intellectually challenging, disagrees respectfully
- lost_tourist: Confused, needs clear directions and help
- hr_manager: Professional, evaluative, discusses compensation
- conference_contact: Networking mode, curious about your work
- team_lead: Runs meetings, asks for input, challenges ideas
- client: Professional but demanding, expects clarity

Return a JSON plan:
{{
    "scenario_type": "one of the available types",
    "character_type": "one of the available types",
    "hidden_objectives": [
        "Specific language pattern the user must practice (3-5 objectives)",
        "e.g. Use 'Could I have...' instead of 'Give me...'",
        "e.g. Ask at least one indirect question",
        "e.g. Use hedging language when disagreeing"
    ],
    "success_criteria": [
        "Measurable criteria for the evaluator",
        "e.g. Used polite request forms at least 3 times",
        "e.g. No direct commands (Give me, Tell me)"
    ],
    "difficulty": 3,
    "target_skills": ["polite_requests", "indirect_questions"],
    "escalation_trigger": "After 5 turns if user is handling well, introduce a complication",
    "escalation_character": "same character but more difficult variant",
    "situation_brief": "Brief setup for the character to know the situation",
    "user_weakness_focus": "The main weakness this session targets",
    "reasoning": "Why this plan is the best choice right now"
}}

Return ONLY valid JSON."""


class PlannerAgent:
    """
    Generates session plans by analyzing the user's profile and history.

    The planner is the strategic brain — it decides WHAT to practice,
    while other agents handle HOW.
    """

    def __init__(self, db: DBSession, llm: Optional[LLMClient] = None):
        self.db = db
        self.llm = llm or LLMClient()

    def generate_plan(self) -> SessionPlan:
        """
        Generate a complete session plan based on user's current state.

        Returns:
            SessionPlan with scenario, character, objectives, and difficulty
        """
        # Gather all context
        context = self._gather_context()

        # Ask LLM to create the plan
        prompt = PLANNER_PROMPT.format(**context)

        raw = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are a precise session planning tool. Return only valid JSON.",
            max_tokens=1024,
            temperature=0.7,  # Some creativity in scenario selection
        )

        plan_data = self._parse_plan(raw)

        return SessionPlan(
            scenario_type=plan_data.get("scenario_type", "casual_chat"),
            character_type=plan_data.get("character_type", "friendly_colleague"),
            hidden_objectives=plan_data.get("hidden_objectives", ["Practice natural conversation"]),
            success_criteria=plan_data.get("success_criteria", ["Maintain conversation flow"]),
            difficulty=int(plan_data.get("difficulty", 3)),
            target_skills=plan_data.get("target_skills", ["fluency"]),
            escalation_trigger=plan_data.get("escalation_trigger", ""),
            escalation_character=plan_data.get("escalation_character", ""),
            situation_brief=plan_data.get("situation_brief", ""),
            user_weakness_focus=plan_data.get("user_weakness_focus", ""),
            reasoning=plan_data.get("reasoning", ""),
        )

    def _gather_context(self) -> dict:
        """Gather all relevant context for the planner."""
        profile = ProfileRepository.ensure_exists(self.db)
        recent_sessions = SessionRepository.get_recent(self.db, limit=5)
        recent_summaries = SummaryRepository.get_recent(self.db, limit=5)
        latest_scores = SkillScoreRepository.get_all_latest(self.db)
        recurring_mistakes = MistakeRepository.get_recurring(self.db, min_frequency=2, limit=5)
        coaching_memories = CoachingMemoryRepository.get_all(self.db)

        # Format recent sessions
        sessions_text = ""
        if recent_sessions:
            for s in recent_sessions:
                sessions_text += f"- {s.session_type} | topic: {s.topic} | difficulty: {s.difficulty_level} | status: {s.status}\n"
        else:
            sessions_text = "No previous sessions."

        # Format recurring mistakes
        mistakes_text = ""
        if recurring_mistakes:
            for m in recurring_mistakes:
                mistakes_text += f"- [{m.category}] '{m.original_text}' → '{m.correction}' (seen {m.frequency}x)\n"
        else:
            mistakes_text = "No recurring mistakes tracked yet."

        # Format skill scores
        scores_text = ""
        if latest_scores:
            for s in latest_scores:
                scores_text += f"- {s.skill_name}: {s.score}/10\n"
        else:
            scores_text = "No skill scores yet."

        # Format coaching observations
        observations_text = ""
        if coaching_memories:
            for m in coaching_memories[:5]:
                observations_text += f"- {m.key}: {m.value}\n"
        else:
            observations_text = "No coaching observations yet."

        # Format completed scenarios (from session topics)
        completed = []
        for s in recent_sessions:
            if s.topic:
                completed.append(s.topic)
        completed_text = ", ".join(completed) if completed else "None yet"

        return {
            "name": profile.name or "User",
            "english_level": profile.current_english_level or "intermediate",
            "career_goal": profile.career_goal or "Not specified",
            "target_role": profile.target_role or "Not specified",
            "interests": ", ".join(profile.interests) if profile.interests else "general topics",
            "weaknesses": json.dumps(profile.weaknesses or []),
            "filler_words": json.dumps(profile.frequent_filler_words or []),
            "speaking_habits": json.dumps(profile.speaking_habits or []),
            "recent_sessions": sessions_text,
            "recurring_mistakes": mistakes_text,
            "skill_scores": scores_text,
            "coaching_observations": observations_text,
            "completed_scenarios": completed_text,
        }

    def _parse_plan(self, raw: str) -> dict:
        """Parse LLM JSON response into a plan dict."""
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

        # Fallback plan if parsing fails
        return {
            "scenario_type": "casual_chat",
            "character_type": "friendly_colleague",
            "hidden_objectives": ["Maintain natural conversation", "Practice fluency"],
            "success_criteria": ["Respond in complete sentences", "Ask follow-up questions"],
            "difficulty": 3,
            "target_skills": ["fluency", "conversation"],
            "situation_brief": "A friendly chat about daily life and interests.",
            "reasoning": "Fallback plan — LLM response could not be parsed.",
        }
