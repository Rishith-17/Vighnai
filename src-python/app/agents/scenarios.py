"""
Scenario Engine.

Scenarios are situations (not scripts) that create natural opportunities
for the user to practice specific language patterns.

Each scenario has:
- A setting and situation
- A character goal (what the character is trying to do)
- User-visible context (light hint, no spoilers about objectives)
- Escalation options (how it can get harder mid-session)

The engine can also generate a dynamic scenario when the planner asks for
something not in the static library.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy.orm import Session as DBSession


@dataclass
class Scenario:
    """A situation-based learning scenario."""
    scenario_type: str
    title: str
    setting: str            # Where this takes place
    situation: str          # What is happening
    character_goal: str     # What the character wants
    user_visible_context: str  # Light hint shown to the user (no spoilers)
    difficulty: int = 3
    escalation_options: list[str] = field(default_factory=list)


# ──────────────────────────────────────────────
# Static Scenario Library
# ──────────────────────────────────────────────

SCENARIO_LIBRARY: dict[str, list[Scenario]] = {
    "restaurant": [
        Scenario(
            scenario_type="restaurant",
            title="Dinner at The Grand",
            setting="An upscale restaurant on a busy evening",
            situation="The user has arrived for dinner and needs to be seated, order drinks and food, and possibly make special requests.",
            character_goal="Provide excellent service, take the order, handle any requests",
            user_visible_context="You've arrived at a nice restaurant for dinner. The waiter is here to help you.",
            difficulty=2,
            escalation_options=[
                "The dish they ordered is unavailable",
                "The wrong order arrives at the table",
                "They need to ask for the bill to be split",
            ],
        ),
        Scenario(
            scenario_type="restaurant",
            title="Lunch Rush Cafe",
            setting="A busy cafe at lunchtime",
            situation="The user wants a quick lunch but has dietary restrictions and needs to ask questions about the menu.",
            character_goal="Help the customer navigate the menu and place an order despite the rush",
            user_visible_context="You're grabbing lunch at a busy cafe. You have some questions about the menu.",
            difficulty=3,
            escalation_options=[
                "The kitchen is running slow and they must decide whether to wait",
                "An ingredient they need is out of stock",
            ],
        ),
    ],
    "job_interview": [
        Scenario(
            scenario_type="job_interview",
            title="Software Engineer Interview",
            setting="A modern office interview room",
            situation="The user is interviewing for a software engineering role. The interviewer will ask about background, projects, and behavioral scenarios.",
            character_goal="Assess whether the candidate is a good fit through probing questions",
            user_visible_context="You're interviewing for a software engineering position. Good luck!",
            difficulty=4,
            escalation_options=[
                "Ask an unexpected curveball question",
                "Challenge a claim they made about a project",
                "Introduce time pressure on a technical explanation",
            ],
        ),
    ],
    "meeting": [
        Scenario(
            scenario_type="meeting",
            title="Sprint Planning Meeting",
            setting="A team meeting room, weekly planning session",
            situation="The user must participate in a planning meeting — sharing updates, giving opinions, and possibly disagreeing professionally.",
            character_goal="Run the meeting, gather input, and push for clear commitments",
            user_visible_context="You're in a team planning meeting. The team lead wants your input.",
            difficulty=4,
            escalation_options=[
                "Ask them to present an idea on the spot",
                "A disagreement arises that they must navigate diplomatically",
            ],
        ),
    ],
    "networking": [
        Scenario(
            scenario_type="networking",
            title="Tech Conference Mixer",
            setting="An evening networking event at a tech conference",
            situation="The user meets a new professional contact and must make conversation, explain their work, and show genuine interest.",
            character_goal="Have a pleasant networking conversation and learn about the user's work",
            user_visible_context="You're at a conference networking event. Someone approaches to chat.",
            difficulty=3,
            escalation_options=[
                "Ask them to explain their work simply to a non-expert",
                "Offer to introduce them to someone important",
            ],
        ),
    ],
    "complaint": [
        Scenario(
            scenario_type="complaint",
            title="Product Return Dispute",
            setting="A customer service desk",
            situation="The user needs to complain about a faulty product and request a resolution, staying assertive but polite.",
            character_goal="Handle the complaint (as the service rep) — or BE the frustrated customer, depending on character",
            user_visible_context="You need to sort out a problem with a product or service.",
            difficulty=3,
            escalation_options=[
                "The first solution offered isn't acceptable",
                "They must escalate to a manager politely",
            ],
        ),
    ],
    "directions": [
        Scenario(
            scenario_type="directions",
            title="Helping a Lost Tourist",
            setting="A city street corner",
            situation="A tourist needs directions to a landmark. The user must give clear spatial directions and helpful advice.",
            character_goal="Get clear directions to their destination",
            user_visible_context="A tourist approaches you asking for directions.",
            difficulty=2,
            escalation_options=[
                "The tourist asks for a restaurant recommendation too",
                "They get confused and need the directions repeated differently",
            ],
        ),
    ],
    "negotiation": [
        Scenario(
            scenario_type="negotiation",
            title="Salary Negotiation",
            setting="An HR office after a job offer",
            situation="The user has a job offer and must negotiate salary confidently, justifying their expectations.",
            character_goal="Reach a fair agreement while managing the budget",
            user_visible_context="You've received a job offer and it's time to discuss compensation.",
            difficulty=5,
            escalation_options=[
                "Push back on their salary number",
                "Ask them to justify their value with specifics",
            ],
        ),
    ],
    "presentation_qa": [
        Scenario(
            scenario_type="presentation_qa",
            title="Post-Presentation Q&A",
            setting="A conference room after the user's presentation",
            situation="The user just presented and must field challenging audience questions confidently.",
            character_goal="Ask insightful and challenging questions about the presentation",
            user_visible_context="You just finished a presentation. Now it's time for questions.",
            difficulty=4,
            escalation_options=[
                "Ask a skeptical or critical question",
                "Follow up if the answer was vague",
            ],
        ),
    ],
    "casual_chat": [
        Scenario(
            scenario_type="casual_chat",
            title="Coffee Break Chat",
            setting="The office kitchen during a coffee break",
            situation="The user chats casually with a colleague about weekend plans, work, and life.",
            character_goal="Have a friendly, natural conversation",
            user_visible_context="You bump into a colleague during a coffee break.",
            difficulty=2,
            escalation_options=[
                "Bring up a mildly controversial opinion",
                "Ask a deeper question about their goals",
            ],
        ),
    ],
    "debate": [
        Scenario(
            scenario_type="debate",
            title="Friendly Debate",
            setting="A relaxed discussion over coffee",
            situation="The user engages in a structured debate on a topic, defending their view against counterarguments.",
            character_goal="Challenge the user's opinions with reasoned counterarguments",
            user_visible_context="Time for a friendly debate. Defend your position!",
            difficulty=5,
            escalation_options=[
                "Present a stronger counterargument",
                "Ask them to argue the opposite side",
            ],
        ),
    ],
    "client_call": [
        Scenario(
            scenario_type="client_call",
            title="Client Project Update",
            setting="A video call with a client",
            situation="The user must give a project status update to a demanding client and manage expectations.",
            character_goal="Get a clear update and reassurance about the project",
            user_visible_context="You're on a call with a client to discuss project progress.",
            difficulty=4,
            escalation_options=[
                "The client expresses concern about a deadline",
                "Ask for a contingency plan",
            ],
        ),
    ],
    "shopping": [
        Scenario(
            scenario_type="shopping",
            title="Electronics Store Help",
            setting="An electronics store",
            situation="The user needs help choosing a product, comparing options, and making a decision.",
            character_goal="Help the customer find the right product",
            user_visible_context="You're shopping for something and need some help deciding.",
            difficulty=2,
            escalation_options=[
                "The item they want is out of budget",
                "They must compare two similar options",
            ],
        ),
    ],
}


class ScenarioEngine:
    """
    Provides scenarios for sessions.

    Picks from the static library or generates a dynamic scenario
    based on the planner's requested type and objectives.
    """

    def __init__(self, db: DBSession):
        self.db = db

    def get_scenario(
        self,
        scenario_type: str,
        difficulty: int = 3,
        objectives: Optional[list[str]] = None,
    ) -> Scenario:
        """
        Get a scenario matching the requested type and difficulty.

        Prefers a scenario close to the target difficulty. Falls back to a
        generated scenario if the type isn't in the library.
        """
        candidates = SCENARIO_LIBRARY.get(scenario_type)

        if candidates:
            # Pick the scenario closest to the target difficulty
            best = min(candidates, key=lambda s: abs(s.difficulty - difficulty))
            # Return a copy with the requested difficulty applied
            return Scenario(
                scenario_type=best.scenario_type,
                title=best.title,
                setting=best.setting,
                situation=best.situation,
                character_goal=best.character_goal,
                user_visible_context=best.user_visible_context,
                difficulty=difficulty,
                escalation_options=list(best.escalation_options),
            )

        # Fallback: generate a generic scenario
        return self._generate_generic(scenario_type, difficulty, objectives or [])

    def _generate_generic(
        self, scenario_type: str, difficulty: int, objectives: list[str]
    ) -> Scenario:
        """Create a generic scenario for an unknown type."""
        return Scenario(
            scenario_type=scenario_type,
            title=f"{scenario_type.replace('_', ' ').title()} Practice",
            setting="A realistic everyday situation",
            situation=(
                f"A {scenario_type.replace('_', ' ')} scenario where the user practices: "
                + ", ".join(objectives[:3]) if objectives else "natural conversation"
            ),
            character_goal="Engage the user in a realistic, natural interaction",
            user_visible_context=f"Let's practice a {scenario_type.replace('_', ' ')} situation.",
            difficulty=difficulty,
            escalation_options=["Introduce a complication", "Raise the stakes"],
        )

    def list_scenario_types(self) -> list[str]:
        """List all available scenario types."""
        return list(SCENARIO_LIBRARY.keys())
