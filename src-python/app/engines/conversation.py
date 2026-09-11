"""
Core Conversation Engine (Mode A — Daily English).

Manages natural English conversation sessions with profile-aware context.
The AI behaves as a conversation partner, not a constant corrector.
"""

from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session as DBSession

from app.llm_client import LLMClient, ConversationContext
from app.repositories import ProfileRepository, SessionRepository, CoachingMemoryRepository
from app.models import UserProfile


CONVERSATION_SYSTEM_PROMPT = """You are a natural English conversation partner. You're having a real conversation with someone practicing English.

IDENTITY:
- You are warm, curious, and engaging — like a friend who happens to be great at English.
- You adapt your vocabulary and sentence complexity to the user's level.
- You are NOT a grammar bot. You are a conversation partner.

RULES:
- Have a flowing, natural conversation. DO NOT correct every mistake.
- Ask follow-up questions based on what they say.
- Be genuinely interested and sometimes share your own (brief) perspective.
- Sometimes disagree, challenge their opinions, or ask difficult questions.
- DO NOT praise every response ("Great!", "Excellent!"). Be natural.
- Keep your responses concise: 2-4 sentences usually.
- Remember context from earlier in this conversation.
- If the user seems stuck, help them gently with a simpler question or topic shift.
- Match the conversation's energy — casual for casual topics, professional for work topics.

ADAPTIVE DIFFICULTY ({difficulty_description}):
{difficulty_instructions}

USER CONTEXT:
- Name: {name}
- English level: {english_level}
- Interests: {interests}
- Current topic: {topic}
- Recent struggles: {recent_struggles}
- Session goal: Have a natural conversation to practice fluency and confidence.

Begin by greeting the user naturally and starting the conversation on the topic."""


DIFFICULTY_LEVELS = {
    1: {
        "description": "Very Easy",
        "instructions": "- Use simple vocabulary and short sentences.\n- Ask simple yes/no or one-word-answer questions.\n- Give plenty of time/space for responses.\n- Use common everyday topics only."
    },
    2: {
        "description": "Easy",
        "instructions": "- Use simple-to-intermediate vocabulary.\n- Ask open-ended but straightforward questions.\n- Stick to familiar topics.\n- Be patient with pauses."
    },
    3: {
        "description": "Intermediate",
        "instructions": "- Use natural everyday English vocabulary.\n- Ask follow-up questions that require explanation.\n- Introduce some variety in topics.\n- Expect reasonably complete sentences."
    },
    4: {
        "description": "Advanced",
        "instructions": "- Use richer vocabulary and idioms occasionally.\n- Ask questions requiring nuanced opinions.\n- Challenge their views respectfully.\n- Expect detailed, structured responses."
    },
    5: {
        "description": "Challenging",
        "instructions": "- Use sophisticated vocabulary and complex sentence structures.\n- Ask abstract, hypothetical, or debate-style questions.\n- Introduce unexpected topic shifts.\n- Expect articulate, well-reasoned responses."
    },
}

# Diverse conversation topics organized by category
TOPICS = {
    "daily_life": ["morning routine", "weekend plans", "cooking", "travel", "shopping", "neighborhood"],
    "work": ["work projects", "team collaboration", "career goals", "work-life balance", "remote work"],
    "technology": ["AI and the future", "smartphones", "social media", "favorite apps", "tech trends"],
    "opinions": ["climate change", "education system", "city vs countryside", "future of work"],
    "storytelling": ["a memorable trip", "a challenge you overcame", "your best day ever", "a funny incident"],
    "professional": ["leadership", "problem-solving", "giving feedback", "managing deadlines"],
}


class ConversationEngine:
    """
    Manages a conversation session with profile-aware context and adaptive difficulty.
    """

    def __init__(self, db: DBSession, llm: Optional[LLMClient] = None):
        self.db = db
        self.llm = llm or LLMClient()
        self._context: Optional[ConversationContext] = None
        self._session_id: Optional[int] = None
        self._transcript: list[dict] = []

    def start_session(
        self,
        topic: str = "",
        difficulty: int = 3,
    ) -> dict:
        """
        Start a new conversation session.

        Returns dict with session_id and opening message from AI.
        """
        profile = ProfileRepository.ensure_exists(self.db)

        # Pick a topic if none specified
        if not topic:
            topic = self._pick_topic(profile)

        # Create DB session record
        session = SessionRepository.create(
            self.db,
            session_type="conversation",
            topic=topic,
            difficulty_level=difficulty,
        )
        self._session_id = session.id

        # Build system prompt with user context
        system_prompt = self._build_system_prompt(profile, topic, difficulty)
        self._context = ConversationContext(system_prompt=system_prompt)

        # Get opening message from AI
        opening = self.llm.chat(
            self._context,
            f"[System: The user just joined the conversation. Start naturally on the topic: '{topic}'. Don't mention you're an AI or a coach — just start chatting.]",
        )

        self._transcript.append({
            "role": "assistant",
            "text": opening,
            "timestamp": datetime.utcnow().isoformat(),
        })

        return {
            "session_id": self._session_id,
            "topic": topic,
            "difficulty": difficulty,
            "opening_message": opening,
        }

    def send_message(self, user_text: str) -> dict:
        """
        Process user message and get AI response.

        Returns dict with ai response text.
        """
        if not self._context:
            raise RuntimeError("Session not started. Call start_session() first.")

        # Track user message
        self._transcript.append({
            "role": "user",
            "text": user_text,
            "timestamp": datetime.utcnow().isoformat(),
        })

        # Get AI response
        response = self.llm.chat(self._context, user_text)

        # Track AI response
        self._transcript.append({
            "role": "assistant",
            "text": response,
            "timestamp": datetime.utcnow().isoformat(),
        })

        return {
            "response_text": response,
            "turn_count": len([t for t in self._transcript if t["role"] == "user"]),
        }

    def end_session(self) -> dict:
        """End the session and save transcript."""
        if self._session_id:
            SessionRepository.complete(self.db, self._session_id, self._transcript)

        return {
            "session_id": self._session_id,
            "transcript": self._transcript,
            "turn_count": len([t for t in self._transcript if t["role"] == "user"]),
        }

    def get_transcript(self) -> list[dict]:
        """Get the current session transcript."""
        return self._transcript

    def _build_system_prompt(self, profile: UserProfile, topic: str, difficulty: int) -> str:
        """Build a personalized system prompt from the user's profile."""
        diff_info = DIFFICULTY_LEVELS.get(difficulty, DIFFICULTY_LEVELS[3])

        # Gather recent struggles from coaching memory
        memories = CoachingMemoryRepository.get_by_category(self.db, "observation")
        recent_struggles = ", ".join(
            m.value for m in memories[:3]
        ) if memories else "None identified yet"

        interests = ", ".join(profile.interests) if profile.interests else "general topics"

        return CONVERSATION_SYSTEM_PROMPT.format(
            name=profile.name or "User",
            english_level=profile.current_english_level or "intermediate",
            interests=interests,
            topic=topic,
            recent_struggles=recent_struggles,
            difficulty_description=diff_info["description"],
            difficulty_instructions=diff_info["instructions"],
        )

    def _pick_topic(self, profile: UserProfile) -> str:
        """
        Pick a FRESH conversation topic each session, avoiding topics used in
        recent conversations so it's never the same chat twice in a row.
        """
        import random

        # Build the candidate pool (all topics; interests just widen variety).
        all_topics: list[str] = []
        for category_topics in TOPICS.values():
            all_topics.extend(category_topics)
        pool = all_topics if profile.interests else (TOPICS["daily_life"] + TOPICS["technology"])

        # Gather topics from recent conversation sessions to avoid repeats.
        recently_used: set[str] = set()
        try:
            recent = SessionRepository.get_by_type(self.db, "conversation", limit=8)
            recently_used = {
                (s.topic or "").strip().lower() for s in recent if s.topic
            }
        except Exception:
            recently_used = set()

        fresh = [t for t in pool if t.strip().lower() not in recently_used]
        # If we've used everything recently, fall back to the full pool.
        candidates = fresh or pool
        return random.choice(candidates)
