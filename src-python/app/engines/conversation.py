"""
Core Conversation Engine (Mode A — Daily English).

Manages natural English conversation sessions with profile-aware context.
The AI behaves as a conversation partner, not a constant corrector.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

from sqlalchemy.orm import Session as DBSession

from app.llm_client import LLMClient, ConversationContext
from app.repositories import ProfileRepository, SessionRepository, CoachingMemoryRepository


@dataclass(frozen=True, slots=True)
class ProfileContext:
    """Bounded prompt inputs, independent of any storage backend."""

    name: str = ""
    current_english_level: str = "intermediate"
    interests: list[str] = field(default_factory=list)
    recent_struggles: list[str] = field(default_factory=list)
    recent_topics: list[str] = field(default_factory=list)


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

    MINIMUM_TURNS = 4

    def __init__(self, db: DBSession | Any, llm: Optional[LLMClient] = None):
        # A raw SQLAlchemy session is accepted for local development and tests;
        # production routes inject owner-scoped dialogue persistence.
        self.persistence = None if isinstance(db, DBSession) else db
        self.db: DBSession | None = db if isinstance(db, DBSession) else getattr(db, "scorer_db", None)
        self.llm = llm or LLMClient()
        self._context: Optional[ConversationContext] = None
        self._session_id: Optional[int | str] = None
        self._transcript: list[dict] = []
        self._topic: str = ""
        self._difficulty: int = 3
        self._mode: str = "conversation"

    @property
    def session_id(self) -> Optional[int | str]:
        return self._session_id

    def start_session(
        self,
        topic: str = "",
        difficulty: int = 3,
        mode: str = "conversation",
    ) -> dict:
        """
        Start a new conversation session.

        Returns dict with session_id and opening message from AI.
        """
        self._mode = mode
        self._difficulty = difficulty
        profile = self._profile_context()

        # Pick a topic if none specified
        if not topic:
            topic = self._pick_topic(profile)
        self._topic = topic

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

        # Create the authoritative session record used by messages, completion,
        # feedback, and progress. Never create a second shadow session per mode.
        if self.persistence is not None:
            self._session_id = self.persistence.create(
                title=topic, difficulty=difficulty, state=self.snapshot()
            )
        else:
            self._session_id = SessionRepository.create(
                self.db, session_type=mode, topic=topic, difficulty_level=difficulty
            ).id

        return {
            "session_id": self._session_id,
            "topic": topic,
            "difficulty": difficulty,
            "opening_message": opening,
        }

    def snapshot(self) -> dict:
        """Return the durable state needed to resume this conversation elsewhere."""
        context = self._context or ConversationContext(system_prompt="")
        return {
            "schema_version": 1,
            "mode_kind": self._mode,
            "topic": self._topic,
            "difficulty": self._difficulty,
            "system_prompt": context.system_prompt,
            "context_messages": [
                {"role": message.role, "content": message.content}
                for message in context.messages
            ],
            "transcript": list(self._transcript),
        }

    @classmethod
    def rehydrate(cls, persistence: Any, session_id: str | int, llm: Optional[LLMClient] = None) -> "ConversationEngine":
        """Rebuild a conversation from durable owner-scoped state."""
        from app.llm_client import Message

        snapshot = persistence.load(session_id)
        engine = cls(persistence, llm=llm)
        engine._session_id = snapshot.session_id
        state = snapshot.state
        engine._mode = str(state.get("mode_kind") or persistence.mode)
        engine._topic = str(state.get("topic") or "")
        engine._difficulty = int(state.get("difficulty") or 3)
        engine._context = ConversationContext(system_prompt=str(state.get("system_prompt") or ""))
        engine._context.messages = [
            Message(role=str(item.get("role") or "user"), content=str(item.get("content") or ""))
            for item in state.get("context_messages") or []
        ]
        engine._transcript = [dict(entry) for entry in snapshot.transcript]
        return engine

    def _profile_context(self) -> "ProfileContext":
        """Read only the bounded profile fields this prompt needs."""
        if self.persistence is not None and getattr(self.persistence, "scorer_db", None) is None:
            values = self.persistence.profile_values()
            return ProfileContext(
                name=str(values.get("name") or ""),
                current_english_level=str(values.get("current_english_level") or "intermediate"),
                interests=list(values.get("interests") or []),
                recent_struggles=list(values.get("recent_struggles") or []),
                recent_topics=list(values.get("recent_topics") or []),
            )
        profile = ProfileRepository.ensure_exists(self.db)
        memories = CoachingMemoryRepository.get_by_category(self.db, "observation")
        recent_topics: list[str] = []
        try:
            recent_topics = [
                str(session.topic or "")
                for session in SessionRepository.get_by_type(self.db, "conversation", limit=8)
            ]
        except Exception:
            recent_topics = []
        return ProfileContext(
            name=str(profile.name or ""),
            current_english_level=str(profile.current_english_level or "intermediate"),
            interests=list(profile.interests or []),
            recent_struggles=[str(memory.value) for memory in memories[:3]],
            recent_topics=recent_topics,
        )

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
        """End the session only when its participant evidence is valid."""
        if not self._session_id:
            return {"session_id": None, "transcript": self._transcript, "turn_count": 0}
        turn_count = len([entry for entry in self._transcript if entry["role"] == "user"])
        if self.persistence is None:
            SessionRepository.complete(
                self.db, self._session_id, self._transcript, minimum_turns=self.MINIMUM_TURNS
            )
            return {
                "session_id": self._session_id,
                "transcript": self._transcript,
                "turn_count": turn_count,
            }
        claim = self.persistence.claim_finalization(self._session_id)
        if claim.is_replay:
            replay = dict(claim.replay_response or {})
            return {
                "session_id": str(self._session_id),
                "transcript": self._transcript,
                "turn_count": int(replay.get("turn_count") or turn_count),
            }
        try:
            report = {
                "session_id": str(self._session_id),
                "mode": self._mode,
                "topic": self._topic,
                "turn_count": turn_count,
            }
            self.persistence.finalize(
                self._session_id,
                claim,
                self.snapshot(),
                report,
                transcript=self._transcript,
                minimum_turns=self.MINIMUM_TURNS,
            )
        except Exception:
            self.persistence.release_finalization(self._session_id, claim)
            raise
        return {
            "session_id": str(self._session_id),
            "transcript": self._transcript,
            "turn_count": turn_count,
        }

    def abandon(self) -> dict:
        """Close an unfinished conversation without making it reportable."""
        if not self._session_id:
            raise RuntimeError("Session not started.")
        if self.persistence is None:
            session = SessionRepository.abandon(self.db, self._session_id, self._transcript)
            status = session.status if session else "abandoned"
            return {"session_id": self._session_id, "status": status}
        result = self.persistence.abandon(self._session_id)
        return {"session_id": result["session_id"], "status": result["status"]}

    def get_transcript(self) -> list[dict]:
        """Get the current session transcript."""
        return self._transcript

    def _build_system_prompt(self, profile: ProfileContext, topic: str, difficulty: int) -> str:
        """Build a personalized system prompt from the user's own profile."""
        diff_info = DIFFICULTY_LEVELS.get(difficulty, DIFFICULTY_LEVELS[3])
        recent_struggles = ", ".join(profile.recent_struggles) or "None identified yet"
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

    def _pick_topic(self, profile: ProfileContext) -> str:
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

        # Avoid repeating topics from this owner's own recent conversations.
        recently_used = {
            topic.strip().lower() for topic in profile.recent_topics if topic.strip()
        }

        fresh = [t for t in pool if t.strip().lower() not in recently_used]
        # If we've used everything recently, fall back to the full pool.
        candidates = fresh or pool
        return random.choice(candidates)
