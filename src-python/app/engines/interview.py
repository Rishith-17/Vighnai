"""
Interview Practice Engine (Mode B).

Conducts dynamic mock interviews that adapt based on user responses.
The interviewer probes deeper, asks follow-ups, and doesn't follow a fixed script.
"""

from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session as DBSession

from app.llm_client import LLMClient, ConversationContext
from app.repositories import ProfileRepository, SessionRepository


INTERVIEW_SYSTEM_PROMPT = """You are a professional job interviewer conducting a realistic mock interview.

ROLE: You are interviewing a candidate for a {target_role} position.

BEHAVIOR:
- Act like a real interviewer — professional, curious, slightly challenging.
- Ask follow-up questions based on the candidate's answers.
- Probe deeper into claims, projects, and experiences they mention.
- Do NOT reveal ideal answers before the candidate attempts them.
- Do NOT praise every answer — be neutral and professional.
- Ask unexpected or pressure questions occasionally.
- Keep questions concise and clear (1-2 sentences).
- Dynamically decide the next question based on the conversation flow.

INTERVIEW FLOW GUIDE (current phase: {phase}):
- introduction: Warm greeting, set the stage
- tell_me_about_yourself: Open-ended self-introduction
- background: Education, experience, career path
- projects: Technical projects, achievements, challenges
- behavioral: Situation-based questions (STAR method scenarios)
- problem_solving: How they think through problems
- pressure: Unexpected questions, handling uncertainty
- closing: Final questions, wrap up

PHASE INSTRUCTIONS:
{phase_instructions}

CANDIDATE PROFILE:
- Name: {name}
- Target role: {target_role}
- Education: {education}
- Career goal: {career_goal}
- Known weaknesses: {interview_weaknesses}

DIFFICULTY LEVEL: {difficulty}/5
- At higher levels: ask harder follow-ups, less preparation time, more pressure questions.

Ask ONE question at a time. Wait for the candidate's response before continuing."""


PHASE_INSTRUCTIONS = {
    "introduction": "Greet the candidate warmly. Briefly explain the interview format. Ask if they're ready.",
    "tell_me_about_yourself": "Ask them to introduce themselves. Listen for structure, confidence, and relevance.",
    "background": "Ask about their education, what drew them to this field, and their career journey so far.",
    "projects": "Ask about a specific project. Then probe: What was the challenge? Why that approach? What would you change?",
    "behavioral": "Ask STAR-format questions: 'Tell me about a time when...' Focus on teamwork, conflict, failure, leadership.",
    "problem_solving": "Present a scenario or problem. Ask them to think through it aloud. Evaluate their reasoning process.",
    "pressure": "Ask unexpected questions. Challenge their answers. Create mild time pressure. Test how they handle uncertainty.",
    "closing": "Ask if they have questions for you. Give brief feedback. Thank them for their time.",
}

INTERVIEW_PHASES = [
    "introduction",
    "tell_me_about_yourself",
    "background",
    "projects",
    "behavioral",
    "problem_solving",
    "pressure",
    "closing",
]


class InterviewEngine:
    """
    Manages a mock interview session with dynamic questioning.
    """

    def __init__(self, db: DBSession, llm: Optional[LLMClient] = None):
        self.db = db
        self.llm = llm or LLMClient()
        self._context: Optional[ConversationContext] = None
        self._session_id: Optional[int] = None
        self._transcript: list[dict] = []
        self._current_phase_index: int = 0
        self._turns_in_phase: int = 0
        self._difficulty: int = 3

    @property
    def current_phase(self) -> str:
        if self._current_phase_index < len(INTERVIEW_PHASES):
            return INTERVIEW_PHASES[self._current_phase_index]
        return "closing"

    def start_session(self, difficulty: int = 3) -> dict:
        """Start a new interview session."""
        profile = ProfileRepository.ensure_exists(self.db)
        self._difficulty = difficulty

        session = SessionRepository.create(
            self.db,
            session_type="interview",
            topic=f"Mock interview for {profile.target_role or 'Software Engineer'}",
            difficulty_level=difficulty,
        )
        self._session_id = session.id

        system_prompt = self._build_system_prompt(profile, "introduction")
        self._context = ConversationContext(system_prompt=system_prompt)

        # Get opening from interviewer
        opening = self.llm.chat(
            self._context,
            "[System: Begin the interview. Greet the candidate and start with the introduction phase.]",
        )

        self._transcript.append({
            "role": "assistant",
            "text": opening,
            "timestamp": datetime.utcnow().isoformat(),
            "phase": self.current_phase,
        })

        return {
            "session_id": self._session_id,
            "opening_message": opening,
            "phase": self.current_phase,
            "difficulty": difficulty,
        }

    def send_message(self, user_text: str) -> dict:
        """Process candidate's answer and get next question."""
        if not self._context:
            raise RuntimeError("Interview not started. Call start_session() first.")

        self._transcript.append({
            "role": "user",
            "text": user_text,
            "timestamp": datetime.utcnow().isoformat(),
            "phase": self.current_phase,
        })

        self._turns_in_phase += 1

        # Advance phase if enough turns have passed
        self._maybe_advance_phase()

        # Update system prompt if phase changed
        if self._turns_in_phase == 0:
            profile = ProfileRepository.ensure_exists(self.db)
            new_prompt = self._build_system_prompt(profile, self.current_phase)
            self._context.system_prompt = new_prompt

        response = self.llm.chat(self._context, user_text)

        self._transcript.append({
            "role": "assistant",
            "text": response,
            "timestamp": datetime.utcnow().isoformat(),
            "phase": self.current_phase,
        })

        return {
            "response_text": response,
            "phase": self.current_phase,
            "turn_count": len([t for t in self._transcript if t["role"] == "user"]),
        }

    def end_session(self) -> dict:
        """End the interview and save transcript."""
        if self._session_id:
            SessionRepository.complete(self.db, self._session_id, self._transcript)

        return {
            "session_id": self._session_id,
            "transcript": self._transcript,
            "phases_covered": list(set(t.get("phase", "") for t in self._transcript)),
            "turn_count": len([t for t in self._transcript if t["role"] == "user"]),
        }

    def _maybe_advance_phase(self):
        """Advance to next phase based on turn count and difficulty."""
        # Higher difficulty = fewer turns per phase (less time to prepare)
        max_turns = max(2, 5 - self._difficulty + 2)

        if self._turns_in_phase >= max_turns and self._current_phase_index < len(INTERVIEW_PHASES) - 1:
            self._current_phase_index += 1
            self._turns_in_phase = 0

    def _build_system_prompt(self, profile, phase: str) -> str:
        """Build interview system prompt with current phase."""
        interview_weaknesses = ", ".join(profile.interview_weaknesses) if profile.interview_weaknesses else "None identified yet"

        return INTERVIEW_SYSTEM_PROMPT.format(
            name=profile.name or "Candidate",
            target_role=profile.target_role or "Software Engineer",
            education=profile.education or "Not specified",
            career_goal=profile.career_goal or "Tech industry",
            interview_weaknesses=interview_weaknesses,
            phase=phase,
            phase_instructions=PHASE_INSTRUCTIONS.get(phase, ""),
            difficulty=self._difficulty,
        )
