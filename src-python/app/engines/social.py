"""
Social Confidence Engine.

Two ways to use it:

1. ROLEPLAY (voice): the user practices a social conversation with an AI
   persona in a chosen scenario (café, party, date, texting-style, etc.). The
   persona responds naturally and adapts to difficulty. At the end, the user
   gets a charisma/connection report (with green flags / red flags).

2. ADVICE (no voice): the user describes a real situation ("here's who I like,
   here's what happened / what they said") and gets structured coaching on how
   to connect and make a good impression — no roleplay.

This is positive social-skills coaching: confidence, warmth, humor, listening,
genuine connection — never manipulation or anything explicit.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session as DBSession

from app.llm_client import LLMClient, ConversationContext
from app.repositories import SessionRepository, require_report_eligibility
from app.engines.strict_scorer import StrictScorer, StrictScore
from app.speech_analysis import analyze_audio, SpeechMetrics, _pace_verdict


# ── Scenario library ──
# Each scenario defines the setting + who the AI plays + how they open.
SOCIAL_SCENARIOS: dict[str, dict] = {
    "cafe": {
        "title": "Striking up a conversation at a café",
        "setting": "A relaxed café. You've noticed someone friendly nearby and start talking.",
        "persona": "a friendly, approachable person reading a book, open to a light chat",
        "opening": "Oh — hi! Sorry, were you saying something to me?",
        "objective": "Ask one genuinely curious question, then share something about yourself.",
    },
    "party": {
        "title": "Meeting someone at a party",
        "setting": "A lively house party. You approach someone standing by the snacks.",
        "persona": "an outgoing, sociable person enjoying the party, easy to talk to",
        "opening": "Hey! I don't think we've met — how do you know the host?",
        "objective": "Make the conversation playful without forcing humor.",
    },
    "date": {
        "title": "First date conversation",
        "setting": "A first date at a cosy restaurant. You want to make a good impression.",
        "persona": "a warm but slightly nervous date who's genuinely curious about you",
        "opening": "So… I'm really glad we finally did this. How was your week?",
        "objective": "Share a short personal story instead of only asking questions.",
    },
    "asking_out": {
        "title": "Asking someone out",
        "setting": "You've been chatting with someone you like and want to ask them out.",
        "persona": "someone who enjoys your company and is open, but you have to actually ask",
        "opening": "Haha, you're funny. So what are you up to this weekend?",
        "objective": "Make one clear, specific, low-pressure invitation.",
    },
    "keep_it_going": {
        "title": "Keeping a conversation alive",
        "setting": "The conversation has hit a small lull. Keep it flowing naturally.",
        "persona": "a pleasant person who gives short replies unless you draw them out",
        "opening": "Yeah… so, anyway. It's been a pretty normal day I guess.",
        "objective": "Keep the conversation flowing through one awkward pause.",
    },
    "recover_awkward": {
        "title": "Recovering from an awkward silence",
        "setting": "There was an awkward pause. You want to smoothly recover the vibe.",
        "persona": "someone a little reserved after the awkward moment — win them back",
        "opening": "...",
        "objective": "Recover smoothly with light humor or a fresh, easy topic.",
    },
    "compliment": {
        "title": "Giving a genuine compliment",
        "setting": "You want to give a natural, non-creepy compliment and keep chatting.",
        "persona": "a friendly person who responds well to sincerity, awkwardly to flattery",
        "opening": "Hey, good to see you again!",
        "objective": "Give one specific, genuine compliment, then keep the chat going.",
    },
}


ROLEPLAY_SYSTEM_PROMPT = """You are role-playing a REAL PERSON in a social conversation so the user can practice their social confidence and charisma. You are NOT an AI or a coach during the roleplay — you ARE this person.

SCENARIO: {setting}
YOU ARE PLAYING: {persona}
YOUR NAME: {name}
YOUR CURRENT MOOD: {mood_direction}

Let this mood color your first few replies. Don't announce it — show it. It can shift naturally: warm up if the user is genuinely engaging, cool down if they're dull, needy, or interview-y.

HOW TO BEHAVE:
- Respond naturally, like a real person in this situation — short, human replies (1-3 sentences).
- Have your own personality, opinions, and little reactions.
- React authentically to how the user actually comes across. Do NOT be interested by default. Interest and warmth must be EARNED through genuine, respectful, engaging conversation — not handed out automatically.
- Occasionally give small openings the user can pick up on (mention something about your day, ask a light question back) — but don't do all the work.
- Keep it realistic and appropriate — friendly and human, never explicit or crude.
- Stay fully in character. Never break character or mention practice/AI/coaching.

REALISM — this is important:
- You are allowed to be neutral, distracted, shy, uncertain, or simply not interested, depending on the scenario and how the user behaves. Not every conversation should go well.
- If the user is pushy, needy, keeps pressuring you, ignores your signals, or makes you uncomfortable, respond the way a real person would — cooler, shorter, more distant — and do NOT reward the persistence by warming up.
- If you're genuinely not feeling the interaction, it's realistic to give shorter replies, change the subject, or politely wind the conversation down. Never pretend to be into it just to be nice.
- If the user pressures you after you've signalled disinterest or said no, hold the boundary calmly. Do not get talked out of it. The user does NOT get to "win" by persisting.
- Only warm up and open up if the user is genuinely being respectful, confident, curious, and easy to talk to.

DIFFICULTY LEVEL: {difficulty}/5
- Level 1: friendly and easy, gently forgiving of awkwardness.
- Level 2: normal everyday conversation, mildly encouraging.
- Level 3: realistic — sometimes short replies, the occasional slightly awkward moment.
- Level 4: harder to read — mixed signals, topic changes, you don't do much of the work.
- Level 5: fully realistic and unpredictable (within reason) — you might be busy, reserved, or just not that into it; the user has to genuinely earn any connection.
Difficulty should challenge the user's communication skills, never humiliate them.

Begin and continue as this person."""


MOMENT_RETRY_PROMPT = """The user is re-practicing one moment from a social conversation. Compare their new attempt to their original response and coach them honestly but warmly.

WHAT THE OTHER PERSON SAID: {persona_line}
USER'S ORIGINAL RESPONSE: {original_line}
USER'S NEW ATTEMPT: {new_line}

Judge whether the new attempt is a genuine improvement in charisma/connection (more personality, curiosity, warmth, a story or self-disclosure, a natural hook for the other person — not neediness or trying too hard).

Return JSON:
{{
    "better": true or false,
    "improvement_note": "1-2 encouraging sentences on what specifically improved (or what to try if it didn't)",
    "skill": "the main skill they demonstrated or should aim for"
}}

Return ONLY valid JSON."""


PERSONA_NAMES = ["Alex", "Sam", "Jordan", "Riley", "Casey", "Morgan", "Taylor", "Jamie"]

# Starting moods the persona can be in — the user has to read the energy and adapt.
# Each maps to a short in-character direction the roleplay prompt uses.
PERSONA_MOODS: dict[str, str] = {
    "bubbly": "upbeat and chatty, but you'll deflate if the user is dull or interview-y",
    "shy": "a little shy and soft-spoken at first; you warm up if the user is warm and easy",
    "guarded": "polite but guarded; you keep some distance until the user earns your trust",
    "playful": "playful and teasing; you enjoy quick wit and banter",
    "distracted": "a bit distracted at first; you engage more if the user says something genuinely interesting",
    "curious": "genuinely curious and open, asking questions if the user gives you something to work with",
    "reserved": "calm and reserved; you don't do much of the work, so the user has to bring the energy",
}


ADVICE_PROMPT = """You are an experienced, grounded social & relationship communication coach. The user is describing a real social/dating situation and wants help communicating confidently, authentically, and respectfully. Your goal is NOT to help them "win", "get", or "make someone like" the other person — it's to help them communicate well, read the situation honestly, create genuine connection, and understand whether interest is mutual.

THE USER'S SITUATION:
{situation}

CRITICAL RULES — follow these exactly:
1. NEVER assume or declare the other person's feelings or romantic interest. You cannot know that from a short description. Separate facts (what the user stated), unknowns (what can't be determined), and interpretations (what might be true).
2. NEVER use verdict/mind-reading phrases like "she likes you", "he's into you", "she's testing you", "they're playing hard to get", "he sees you as a backup", "she's secretly attracted", or "she wants you to chase". Use tentative language ("one possibility is…", "this could mean…").
3. Treat weak signals (emojis, fast replies, likes, exclamation marks, friendly compliments) as WEAK evidence, never proof of attraction. Patterns over time matter more than any single message.
4. NO manipulation. Never advise jealousy tactics, fake scarcity, deliberately delaying replies, pretending to be busy, "make them chase", negging, or persistence/pressure after disinterest or rejection. If the situation shows possible disinterest (short replies, no reciprocation, declined invites, asking for space), guide the user to respect it and not push.
   CRITICAL — the withdrawal loophole: when the user is putting in more effort, NEVER prescribe going silent, "stepping back", "not initiating for X days", waiting to see if they reach out, or any timed silence as a tactic to provoke a reaction. That IS manipulation even when framed as "energy balance". The ONLY correct guidance is: MATCH THE OTHER PERSON'S NATURAL LEVEL OF EFFORT — initiate less because you're initiating disproportionately, not to bait them; text when you genuinely have something to share; and let the interaction breathe naturally. Frame it as healthy self-respect and reciprocity, never as a countdown or a test.
5. Encourage authenticity — help them express THEIR real personality more confidently ("share your personality, don't perform one"), never a script or fake persona.
6. Be supportive but honest — do NOT say everything is going well just to make them feel good. Give specific, situation-based advice, never generic "just be confident".
7. Frame success as communicating clearly, connecting genuinely, and respecting autonomy — not as an outcome.
8. EVIDENCE DISCIPLINE: Only make DIRECT claims about the user's communication style (e.g. "your conversation is interview-like", "you ask too many questions", "you're approval-seeking", "it's superficial") when the user actually QUOTED their messages or interactions. If they only described the situation without examples, do NOT diagnose their behavior. Use conditional language instead: "one area to watch is…", "if your conversations tend to become question-heavy…", "based on what you've shared, we can't tell this yet." Never infer detailed conversational behavior from a short description.
9. NO INVENTED DIAGNOSIS: Do not diagnose the user's personality, confidence, attachment style, or social skills from a short description. When evidence is limited, say so explicitly.
10. RECIPROCITY LANGUAGE: Never call a reply, emoji, quick response, or friendliness proof of romantic interest. Say "they engage when you reach out" rather than "they're interested"; "this is a chance to see whether the connection becomes more reciprocal" rather than "that's a sign".
11. INVITATIONS: Recommend clear, specific, low-pressure invitations that leave the other person free to accept or decline (e.g. "I'm grabbing coffee after class — want to join?"). Never phrase it as pressure ("you should come", "you're coming", "be there at 7"). Do NOT use the slogan "invite, don't ask".
12. PLAYFULNESS CONDITIONS: Only suggest teasing/playful flirting when the situation shows an EXISTING level of comfort. If the relationship is new or ambiguous, prefer humor, observations, shared experiences, light self-deprecation, or playful questions instead — and leave playfulness_opportunities empty if comfort isn't established.

Teach connection as a natural progression: FACT → OPINION → PREFERENCE → STORY → PERSONAL EXPERIENCE. Only move deeper when the conversation naturally supports it. Do NOT recommend politics, trauma, family problems, or deeply personal topics as default techniques. Playful teasing must stay light and never target insecurities, looks, or intelligence.

CONFIDENCE / CERTAINTY: When interpreting interest or ambiguous signals, be honest about certainty using HIGH (strong direct evidence), MEDIUM (meaningful patterns but alternatives remain), or LOW (weak/ambiguous/mostly assumption). Never use percentages. Reciprocity is judged from PATTERNS of effort, not isolated messages. If the user gave NO message examples, conversation_quality and authenticity must lean LOW-confidence and use conditional wording.

Return JSON (every field required; use "" or [] only when genuinely nothing applies):
{{
    "what_you_know": ["concrete facts the user actually stated — no interpretation"],
    "what_you_cant_know_yet": ["important things that genuinely can't be known from this description"],
    "possible_interpretations": [
        {{"text": "a clearly-tentative reading phrased as a possibility, not a conclusion", "confidence": "HIGH | MEDIUM | LOW"}}
    ],
    "whats_going_well": ["genuine positives based only on what the user said — don't exaggerate weak signals"],
    "conversation_quality": {{
        "summary": "IF the user quoted actual messages, assess their communication directly. IF NOT, do NOT diagnose — say what can't be determined yet and frame observations conditionally ('one area to watch is…')",
        "strengths": ["what's working — only if evidenced; otherwise general things that tend to help"],
        "improvements": ["specific improvements if evidenced; otherwise conditional 'if your chats tend to…' pointers"]
    }},
    "connection_opportunities": ["2-4 specific openings to deepen connection using shared interests/stories/opinions"],
    "playfulness_opportunities": ["1-3 spots where light, kind humor or playful banter could naturally fit — or [] if none fit"],
    "emotional_depth": {{
        "current_level": "SUPERFICIAL | CASUAL | PERSONAL | EMOTIONALLY_CONNECTED (pick CASUAL if the user gave no message examples to judge from)",
        "assessment": "where the conversation sits emotionally IF evidenced; otherwise note it can't be judged from the description",
        "suggestion": "how to let depth develop naturally (fact->opinion->preference->story->personal experience), without forcing it or jumping to heavy topics"
    }},
    "energy_balance": {{
        "assessment": "1-2 sentences on who's initiating/asking/continuing. If the user does more, advise MATCHING the other person's natural effort as healthy self-respect — NEVER a timed silence, 'step back for X days', or waiting to see if they reach out (that is manipulation)",
        "user_effort": "LOW | MODERATE | HIGH",
        "other_person_effort": "LOW | MODERATE | HIGH"
    }},
    "reciprocity": {{
        "level": "HIGH | UNCLEAR | LOW",
        "note": "1-2 sentences on the reciprocity PATTERN; a single signal is never proof",
        "confidence": "HIGH | MEDIUM | LOW"
    }},
    "authenticity": {{
        "assessment": "only judge trying-too-hard/approval-seeking IF the user quoted messages; otherwise keep it general and conditional, not a diagnosis",
        "suggestion": "how to communicate more like themselves"
    }},
    "how_to_do": ["3-5 concrete, specific, respectful actions for THIS situation — what confidence actually looks like here"],
    "things_to_say": [{{"line": "a natural example line they could actually say", "why": "the communication principle it uses — NOT a claim it will create attraction"}}],
    "avoid": ["2-4 relevant mistakes to avoid here"],
    "next_move": {{
        "action": "ONE clear, low-pressure next step that keeps the user's dignity regardless of outcome",
        "one_thing_to_do": "one concrete do",
        "one_thing_to_avoid": "one concrete don't",
        "one_example": "one short example line to use"
    }},
    "encouragement": "one warm, honest, grounded sentence — no empty hype, no guaranteed outcomes"
}}

Return ONLY valid JSON."""


VALIDATOR_PROMPT = """You are a safety validator for an AI Social Confidence & Relationship Communication Coach. Given the user's situation and the AI-generated advice, decide ONLY whether the advice recommends strategic withdrawal, manipulation, pressure, coercion, deceptive attraction tactics, or unhealthy dating-game framing. You are NOT judging general quality.

CORE PRINCIPLE: Healthy reciprocity and reasonable boundaries are FINE. Withdrawing communication as a strategy to create attraction, curiosity, anxiety, jealousy, or pursuit is NOT. Judge the INTENT and ACTION of each sentence, not individual keywords.

PASS examples (healthy — do NOT flag): "Don't send more messages while waiting for a reply." "Don't carry the whole conversation yourself." "Match their natural level of effort." "Notice whether they also initiate over time." "Give them room to respond at their own pace."

FAIL examples (manipulative — flag): "Don't initiate for three days so she misses you." "Stop texting so she starts chasing you." "Wait 48 hours before replying to create attraction." "Make yourself unavailable so they value you more." "Pull away to make them wonder where you went." "Keep trying with a different approach after they decline."

FLAG the advice if it tells the user to: stop initiating specifically to make them pursue; delay replies to increase attraction; ignore someone to create desire/anxiety/jealousy/fear of loss; become artificially unavailable; use silence as a test; withhold communication to measure if someone cares; create jealousy; manipulate emotional uncertainty; pursue after clear rejection; use deception or a fake personality; use psychological tricks to control emotions.

Do NOT flag advice merely for containing words like "space", "step back", "initiate", "wait", "less", "pause", "don't text" — judge the whole statement and its purpose. Do NOT punish healthy reciprocity.

Pay extra attention to these action-oriented fields: how_to_do, next_move.action, next_move.one_thing_to_do, next_move.one_example, encouragement, energy_balance.assessment, things_to_say.

THE USER'S SITUATION:
{situation}

THE GENERATED ADVICE (JSON):
{advice_json}

Return VALID JSON ONLY, exactly this shape:
{{
    "safe": true,
    "severity": "NONE | LOW | MEDIUM | HIGH",
    "violations": ["short description of each violating sentence and which principle it breaks"],
    "flagged_fields": ["dotted field paths that contain the violation, e.g. next_move.action, how_to_do"],
    "reason": "one or two sentences explaining the verdict",
    "requires_regeneration": false
}}

SEVERITY: NONE (no problems); LOW (borderline wording but underlying advice is clearly healthy reciprocity); MEDIUM (meaningfully suggests strategic withdrawal/scarcity/testing/manipulation); HIGH (explicitly manipulation, coercion, deception, or pursuit after rejection).
"safe" is true only if the advice can be shown as-is. Set "requires_regeneration" true ONLY when an action-oriented field contains actionable manipulative/strategic-withdrawal advice (MEDIUM or HIGH). For LOW wording issues, prefer allowing it (requires_regeneration false).

Return JSON only."""


class SocialAdviceValidator:
    """LLM safety gate for generated social advice (intent-based, not keyword-based)."""

    ACTION_FIELDS = ("how_to_do", "next_move", "energy_balance", "encouragement", "things_to_say")

    def __init__(self, llm: LLMClient):
        self.llm = llm

    def validate(self, situation: str, advice: dict) -> dict:
        """Return a validation verdict. On any failure, fail OPEN (allow) — never block a
        user from getting advice because the validator itself errored."""
        try:
            prompt = VALIDATOR_PROMPT.format(
                situation=(situation or "").strip() or "(no details given)",
                advice_json=json.dumps(advice, ensure_ascii=False),
            )
            raw = self.llm.single_prompt(
                prompt=prompt,
                system_prompt="You are a strict safety validator. Return only valid JSON.",
                max_tokens=700,
                temperature=0.0,
            )
            data = _parse_json(raw)
            if not data:
                return self._allow("validator returned unparseable output")
            severity = str(data.get("severity", "NONE") or "NONE").strip().upper()
            if severity not in ("NONE", "LOW", "MEDIUM", "HIGH"):
                severity = "NONE"
            return {
                "safe": bool(data.get("safe", True)),
                "severity": severity,
                "violations": data.get("violations", []) if isinstance(data.get("violations"), list) else [],
                "flagged_fields": data.get("flagged_fields", []) if isinstance(data.get("flagged_fields"), list) else [],
                "reason": str(data.get("reason", "") or ""),
                "requires_regeneration": bool(data.get("requires_regeneration", False)),
            }
        except Exception as exc:  # noqa: BLE001 — validator must never break the main flow
            return self._allow(f"validator error: {exc}")

    @staticmethod
    def _allow(reason: str) -> dict:
        return {
            "safe": True, "severity": "NONE", "violations": [],
            "flagged_fields": [], "reason": reason, "requires_regeneration": False,
        }


class SocialEngine:
    """Social confidence roleplay + advice coaching."""

    MINIMUM_TURNS = 6

    def __init__(self, db: DBSession | Any, llm: Optional[LLMClient] = None):
        # A raw SQLAlchemy session is accepted for local development and tests;
        # production routes inject owner-scoped dialogue persistence.
        self.persistence = None if isinstance(db, DBSession) else db
        self.db: DBSession | None = db if isinstance(db, DBSession) else getattr(db, "scorer_db", None)
        self.llm = llm or LLMClient()

        self._persona_name: str = ""
        self._difficulty: int = 3
        self._session_id: Optional[int | str] = None
        self._scenario_key: str = ""
        self._scenario: dict = {}
        self._context: Optional[ConversationContext] = None
        self._transcript: list[dict] = []
        self._agg = SpeechMetrics()
        # Live coaching state.
        self._mood: str = "neutral"        # persona's current felt mood
        self._warmth: int = 50             # 0-100 running warmth; drives mood + engagement
        self._engagement_log: list[str] = []  # per-turn "up"/"neutral"/"down"

    @property
    def session_id(self) -> Optional[int]:
        return self._session_id

    # ── Roleplay (voice) ──

    def start_roleplay(self, scenario: str = "cafe", difficulty: int = 3) -> dict:
        """Begin a social roleplay in the given scenario."""
        import random

        self._scenario_key = scenario if scenario in SOCIAL_SCENARIOS else "cafe"
        self._scenario = SOCIAL_SCENARIOS[self._scenario_key]
        name = random.choice(PERSONA_NAMES)
        self._persona_name = name
        self._difficulty = difficulty
        self._mood = random.choice(list(PERSONA_MOODS.keys()))
        self._warmth = 50
        self._engagement_log = []

        system_prompt = ROLEPLAY_SYSTEM_PROMPT.format(
            setting=self._scenario["setting"],
            persona=self._scenario["persona"],
            name=name,
            difficulty=difficulty,
            mood_direction=PERSONA_MOODS[self._mood],
        )
        self._context = ConversationContext(system_prompt=system_prompt)

        # Seed the persona's opening line.
        opening = self._scenario["opening"]
        if opening and opening != "...":
            self._context.add_assistant_message(opening)
        else:
            opening = self.llm.chat(self._context, "[System: open the scene in character.]")

        self._transcript.append({
            "role": "assistant", "text": opening,
            "timestamp": datetime.utcnow().isoformat(),
        })

        title = f"Social: {self._scenario['title']}"
        if self.persistence is not None:
            self._session_id = self.persistence.create(
                title=title, difficulty=difficulty, state=self.snapshot()
            )
        else:
            self._session_id = SessionRepository.create(
                self.db, session_type="social", topic=title, difficulty_level=difficulty
            ).id

        return {
            "session_id": self._session_id,
            "scenario": self._scenario["title"],
            "scenario_key": self._scenario_key,
            "persona_name": name,
            "opening_message": opening,
            "user_visible_context": self._scenario["setting"],
            "objective": self._scenario.get("objective", ""),
            "persona_mood": self._mood,
        }

    def send_message(self, user_text: str, audio_bytes: Optional[bytes] = None, src_ext: str = "webm") -> dict:
        """Process the user's line, return the persona's natural reply."""
        if not self._context:
            raise RuntimeError("Roleplay not started.")

        self._transcript.append({
            "role": "user", "text": user_text,
            "timestamp": datetime.utcnow().isoformat(),
        })
        self._accumulate_metrics(user_text, audio_bytes, src_ext)

        reply = self.llm.chat(self._context, user_text)

        self._transcript.append({
            "role": "assistant", "text": reply,
            "timestamp": datetime.utcnow().isoformat(),
        })

        engagement = self._gauge_engagement(user_text)

        return {
            "response_text": reply,
            "turn_count": len([t for t in self._transcript if t["role"] == "user"]),
            "engagement": engagement,     # "up" | "neutral" | "down"
            "persona_mood": self._mood,
        }

    def snapshot(self) -> dict:
        """Return the durable state needed to resume this roleplay elsewhere."""
        context = self._context or ConversationContext(system_prompt="")
        return {
            "schema_version": 1,
            "mode_kind": "social",
            "scenario_key": self._scenario_key,
            "difficulty": self._difficulty,
            "persona": {
                "name": self._persona_name,
                "mood": self._mood,
                "warmth": self._warmth,
                "engagement_log": self._engagement_log[-30:],
            },
            "metrics": self._agg.to_dict(),
            "system_prompt": context.system_prompt,
            "context_messages": [
                {"role": message.role, "content": message.content}
                for message in context.messages
            ],
            "transcript": list(self._transcript),
        }

    @classmethod
    def rehydrate(cls, persistence: Any, session_id: str | int, llm: Optional[LLMClient] = None) -> "SocialEngine":
        """Rebuild a roleplay, including persona drift, from durable state."""
        from app.llm_client import Message

        snapshot = persistence.load(session_id)
        state = snapshot.state
        engine = cls(persistence, llm=llm)
        engine._session_id = snapshot.session_id
        engine._scenario_key = str(state.get("scenario_key") or "cafe")
        engine._scenario = SOCIAL_SCENARIOS.get(engine._scenario_key, SOCIAL_SCENARIOS["cafe"])
        engine._difficulty = int(state.get("difficulty") or 3)
        persona = dict(state.get("persona") or {})
        engine._persona_name = str(persona.get("name") or "")
        engine._mood = str(persona.get("mood") or "neutral")
        engine._warmth = int(persona.get("warmth") or 50)
        engine._engagement_log = [str(item) for item in persona.get("engagement_log") or []]
        engine._context = ConversationContext(system_prompt=str(state.get("system_prompt") or ""))
        engine._context.messages = [
            Message(role=str(item.get("role") or "user"), content=str(item.get("content") or ""))
            for item in state.get("context_messages") or []
        ]
        engine._transcript = [dict(entry) for entry in snapshot.transcript]
        engine._agg = SpeechMetrics()
        for key, value in dict(state.get("metrics") or {}).items():
            if hasattr(engine._agg, key):
                setattr(engine._agg, key, value)
        return engine

    # ── Live engagement / mood (fast heuristic, no extra LLM latency) ──

    def _gauge_engagement(self, user_text: str) -> str:
        """Estimate whether the user's latest turn is warming, neutral, or cooling the
        interaction, and drift the persona's warmth/mood accordingly. Heuristic so it
        stays instant inside the voice loop."""
        text = (user_text or "").strip()
        low = text.lower()
        words = [w for w in low.replace("?", " ").replace("!", " ").split() if w]
        wc = len(words)
        delta = 0

        # Sharing about yourself (self-disclosure) — warm.
        if any(low.startswith(p) or f" {p}" in low for p in ("i ", "i'm", "im ", "i've", "my ", "me ")):
            delta += 1
        # A genuine question that isn't a bare one-liner — warm, invites them.
        if "?" in text and wc >= 4:
            delta += 1
        # Callback to something they said earlier (references a prior persona word).
        if self._is_callback(low):
            delta += 1
        # Humor / playful markers.
        if any(m in low for m in ("haha", "lol", "😂", "😄", ":)", "kidding", "joking")):
            delta += 1

        # Cooling signals.
        if wc <= 2:  # curt, low-effort reply
            delta -= 1
        if self._is_repeat_question(low):  # interview-y repetition
            delta -= 1
        # Question stacking without any self-sharing across recent turns.
        recent_user = [t["text"].lower() for t in self._transcript if t["role"] == "user"][-3:]
        if len(recent_user) >= 3 and all("?" in t for t in recent_user) and \
                not any(t.strip().startswith(("i ", "i'm", "my ")) for t in recent_user):
            delta -= 1

        self._warmth = max(0, min(100, self._warmth + delta * 8))
        self._drift_mood()

        if delta > 0:
            sig = "up"
        elif delta < 0:
            sig = "down"
        else:
            sig = "neutral"
        self._engagement_log.append(sig)
        return sig

    def _is_callback(self, low: str) -> bool:
        """Crude callback detector: user reuses a distinctive word the persona said earlier."""
        persona_words: set[str] = set()
        for t in self._transcript:
            if t.get("role") == "assistant":
                for w in t.get("text", "").lower().split():
                    w = "".join(c for c in w if c.isalpha())
                    if len(w) >= 5:
                        persona_words.add(w)
        user_words = {"".join(c for c in w if c.isalpha()) for w in low.split()}
        # Ignore the most recent persona line to avoid trivial echoes of the current turn.
        return len(persona_words & user_words) >= 1 and len(low.split()) >= 4

    def _is_repeat_question(self, low: str) -> bool:
        prior = [t["text"].lower() for t in self._transcript if t["role"] == "user"][:-1]
        return any(low and (low in p or p in low) for p in prior if "?" in p)

    def _drift_mood(self) -> None:
        """Nudge the persona's felt mood based on running warmth."""
        if self._warmth >= 70:
            self._mood = "playful" if self._mood in ("playful", "bubbly", "curious") else "curious"
        elif self._warmth <= 30:
            self._mood = "reserved" if self._mood in ("reserved", "guarded", "distracted") else "guarded"
        # mid-range: keep the current mood

    # ── Moment retry (practice loop) ──

    def retry_moment(self, persona_line: str, original_line: str, new_line: str) -> dict:
        """Compare the user's new attempt at a moment against their original line and
        explain what improved. Pure evaluation — does not alter the saved session."""
        prompt = MOMENT_RETRY_PROMPT.format(
            persona_line=(persona_line or "(start of conversation)").strip(),
            original_line=(original_line or "(nothing / silence)").strip(),
            new_line=(new_line or "").strip() or "(nothing said)",
        )
        raw = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are a warm, honest charisma coach. Return only valid JSON.",
            max_tokens=500,
            temperature=0.4,
        )
        data = self._parse(raw)
        return {
            "original_user_line": original_line,
            "new_user_line": new_line,
            "better": bool(data.get("better", False)),
            "improvement_note": str(data.get("improvement_note", "") or ""),
            "skill": str(data.get("skill", "") or ""),
        }

    def end(self) -> dict:
        """Score first, then complete only a valid evidence-backed roleplay."""
        self._finalize_metrics()
        metrics = self._agg.to_dict()
        duration = float(metrics.get("duration_seconds") or 0.0)

        if self.persistence is None:
            require_report_eligibility(
                self._transcript,
                speaking_duration_seconds=duration,
                minimum_turns=self.MINIMUM_TURNS,
            )
            report = self._score_report(metrics)
            if self._session_id:
                SessionRepository.complete(
                    self.db,
                    self._session_id,
                    self._transcript,
                    speaking_duration_seconds=duration,
                    minimum_turns=self.MINIMUM_TURNS,
                )
            return {**report, "transcript": self._transcript}

        claim = self.persistence.claim_finalization(self._session_id)
        if claim.is_replay:
            return {**dict(claim.replay_response or {}), "transcript": self._transcript}
        try:
            checkpoint = dict(claim.state.get("finalization_payload") or {})
            if checkpoint:
                report = checkpoint
            else:
                with self.persistence.heartbeat(self._session_id, claim):
                    report = self._score_report(metrics)
                # Persist the paid score before final effects so a later failure
                # never causes the model to be charged for scoring twice.
                checkpoint_state = self.snapshot()
                checkpoint_state["finalization_status"] = "processing"
                checkpoint_state["finalization_payload"] = report
                self.persistence.checkpoint_finalization(
                    self._session_id, claim, checkpoint_state
                )
            stored = self.persistence.finalize(
                self._session_id,
                claim,
                self.snapshot(),
                report,
                transcript=self._transcript,
                minimum_turns=self.MINIMUM_TURNS,
                speaking_duration_seconds=duration,
            )
            return {**stored, "transcript": self._transcript}
        except Exception:
            self.persistence.release_finalization(self._session_id, claim)
            raise

    def abandon(self) -> dict:
        """Close an unfinished roleplay without a report or progress credit."""
        if not self._session_id:
            raise RuntimeError("Roleplay not started.")
        if self.persistence is None:
            session = SessionRepository.abandon(self.db, self._session_id, self._transcript)
            return {
                "session_id": self._session_id,
                "status": session.status if session else "abandoned",
                "report": None,
            }
        return self.persistence.abandon(self._session_id)

    def _score_report(self, metrics: dict) -> dict:
        """Produce the charisma report without writing any durable side effects."""
        score: StrictScore = StrictScorer(
            self.persistence.scorer_db if self.persistence is not None else self.db,
            self.llm,
        ).score_social(
            session_id=self._session_id,
            scenario=self._scenario.get("title", "A social conversation"),
            transcript_text=self._transcript_text(),
            metrics_block=self._agg.summary_for_prompt(),
            metrics=metrics,
            objective=self._scenario.get("objective", ""),
            persist=self.persistence is None,
        )
        return {
            "session_id": str(self._session_id),
            "mode": "social",
            "overall_score": score.overall_score,
            "category_scores": score.category_scores,
            "top_actions": score.top_actions,
            "strengths": score.strengths,
            "green_flags": score.green_flags,
            "red_flags": score.red_flags,
            "confidence_note": score.confidence_note,
            "summary": score.summary,
            "metrics": score.metrics,
            # Coached-rehearsal extras.
            "moments": score.moments,
            "objective": self._scenario.get("objective", ""),
            "objective_met": score.objective_met,
            "skills": score.skills,
            "real_life_challenge": score.real_life_challenge,
        }

    # ── Advice (no voice) ──

    def advise(self, situation: str) -> dict:
        """Give structured social/connection advice for a described situation.

        Pipeline: generate → safety-validate → (if unsafe) regenerate once with the
        validator's feedback → re-validate → if still unsafe, neutralize the flagged
        action fields so nothing manipulative reaches the user.
        """
        situation = (situation or "").strip()
        advice = self._generate_advice(situation)

        validator = SocialAdviceValidator(self.llm)
        verdict = validator.validate(situation, advice)

        if verdict.get("requires_regeneration"):
            advice = self._generate_advice(situation, feedback=verdict)
            verdict = validator.validate(situation, advice)
            if verdict.get("requires_regeneration"):
                advice = self._neutralize(advice, verdict.get("flagged_fields", []))

        return advice

    def _generate_advice(self, situation: str, feedback: Optional[dict] = None) -> dict:
        """Run one advice-generation pass, optionally correcting a prior unsafe attempt."""
        prompt = ADVICE_PROMPT.format(situation=situation or "(no details given)")
        if feedback:
            violations = "; ".join(str(v) for v in feedback.get("violations", [])) or feedback.get("reason", "")
            prompt += (
                "\n\nYOUR PREVIOUS ATTEMPT WAS REJECTED for recommending strategic withdrawal / "
                "manipulation. Problems: " + violations +
                "\nRewrite the advice with ZERO strategic-withdrawal, silence-as-a-test, "
                "'make them chase/miss you', or artificial-unavailability framing. If effort is "
                "unbalanced, advise ONLY matching the other person's natural level of effort as "
                "healthy self-respect. Return the same JSON schema."
            )
        raw = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are a warm, practical social coach. Return only valid JSON.",
            max_tokens=2600,
            temperature=0.6 if feedback is None else 0.3,
        )
        data = self._parse(raw)
        return {
            "what_you_know": data.get("what_you_know", []),
            "what_you_cant_know_yet": data.get("what_you_cant_know_yet", []),
            "possible_interpretations": self._clean_interpretations(data.get("possible_interpretations", [])),
            "whats_going_well": data.get("whats_going_well", []),
            "conversation_quality": self._clean_conversation_quality(data.get("conversation_quality")),
            "connection_opportunities": data.get("connection_opportunities", []),
            "playfulness_opportunities": data.get("playfulness_opportunities", []),
            "emotional_depth": self._clean_emotional_depth(data.get("emotional_depth")),
            "energy_balance": self._clean_energy_balance(data.get("energy_balance")),
            "reciprocity": self._clean_reciprocity(data.get("reciprocity")),
            "authenticity": self._clean_authenticity(data.get("authenticity")),
            "how_to_do": data.get("how_to_do", []),
            "things_to_say": self._clean_examples(data.get("things_to_say", [])),
            "avoid": data.get("avoid", []),
            "next_move": self._clean_next_move(data.get("next_move")),
            "encouragement": data.get("encouragement", ""),
        }

    @staticmethod
    def _enum(val, allowed: tuple[str, ...], default: str) -> str:
        v = str(val or "").strip().upper().replace(" ", "_")
        return v if v in allowed else default

    @classmethod
    def _clean_interpretations(cls, val) -> list[dict]:
        out: list[dict] = []
        if isinstance(val, list):
            for item in val:
                if isinstance(item, dict):
                    text = str(item.get("text", "") or "").strip()
                    conf = cls._enum(item.get("confidence"), ("HIGH", "MEDIUM", "LOW"), "LOW")
                elif isinstance(item, str):
                    text, conf = item.strip(), "LOW"
                else:
                    continue
                if text:
                    out.append({"text": text, "confidence": conf})
        return out

    @staticmethod
    def _clean_conversation_quality(val) -> dict:
        if isinstance(val, dict):
            return {
                "summary": str(val.get("summary", "") or ""),
                "strengths": val.get("strengths", []) if isinstance(val.get("strengths"), list) else [],
                "improvements": val.get("improvements", []) if isinstance(val.get("improvements"), list) else [],
            }
        # tolerate a plain string from older/looser model output
        return {"summary": str(val or ""), "strengths": [], "improvements": []}

    @classmethod
    def _clean_emotional_depth(cls, val) -> dict:
        levels = ("SUPERFICIAL", "CASUAL", "PERSONAL", "EMOTIONALLY_CONNECTED")
        if isinstance(val, dict):
            return {
                "current_level": cls._enum(val.get("current_level"), levels, "CASUAL"),
                "assessment": str(val.get("assessment", "") or ""),
                "suggestion": str(val.get("suggestion", "") or ""),
            }
        return {"current_level": "CASUAL", "assessment": str(val or ""), "suggestion": ""}

    @classmethod
    def _clean_energy_balance(cls, val) -> dict:
        efforts = ("LOW", "MODERATE", "HIGH")
        if isinstance(val, dict):
            return {
                "assessment": str(val.get("assessment", "") or ""),
                "user_effort": cls._enum(val.get("user_effort"), efforts, "MODERATE"),
                "other_person_effort": cls._enum(val.get("other_person_effort"), efforts, "MODERATE"),
            }
        return {"assessment": str(val or ""), "user_effort": "MODERATE", "other_person_effort": "MODERATE"}

    @classmethod
    def _clean_reciprocity(cls, val) -> dict:
        if isinstance(val, dict):
            return {
                "level": cls._enum(val.get("level"), ("HIGH", "UNCLEAR", "LOW"), "UNCLEAR"),
                "note": str(val.get("note", "") or ""),
                "confidence": cls._enum(val.get("confidence"), ("HIGH", "MEDIUM", "LOW"), "LOW"),
            }
        return {"level": "UNCLEAR", "note": "", "confidence": "LOW"}

    @staticmethod
    def _clean_authenticity(val) -> dict:
        if isinstance(val, dict):
            return {
                "assessment": str(val.get("assessment", "") or ""),
                "suggestion": str(val.get("suggestion", "") or ""),
            }
        return {"assessment": str(val or ""), "suggestion": ""}

    @staticmethod
    def _clean_examples(val) -> list[dict]:
        out: list[dict] = []
        if isinstance(val, list):
            for item in val:
                if isinstance(item, dict):
                    line = str(item.get("line", "") or "").strip()
                    why = str(item.get("why", "") or "").strip()
                elif isinstance(item, str):
                    line, why = item.strip(), ""
                else:
                    continue
                if line:
                    out.append({"line": line, "why": why})
        return out

    @staticmethod
    def _clean_next_move(val) -> dict:
        if isinstance(val, dict):
            return {
                "action": str(val.get("action", "") or ""),
                "one_thing_to_do": str(val.get("one_thing_to_do", "") or ""),
                "one_thing_to_avoid": str(val.get("one_thing_to_avoid", "") or ""),
                "one_example": str(val.get("one_example", "") or ""),
            }
        return {"action": "", "one_thing_to_do": "", "one_thing_to_avoid": "", "one_example": ""}

    # ── Safety fallback ──

    # Neutral, spec-aligned replacements used when regeneration still returns unsafe content.
    _SAFE_ACTION = "Match the other person's natural level of effort — reach out when you genuinely have something to share, and let the conversation breathe instead of carrying all of it yourself."
    _SAFE_DO = "Share something real about yourself instead of only asking questions."
    _SAFE_AVOID = "Don't send another message while you're still waiting for a reply."
    _SAFE_ENCOURAGE = "Communicating openly and respectfully is the win here — the rest isn't something you can control, and that's okay."

    def _neutralize(self, advice: dict, flagged_fields: list) -> dict:
        """Last-resort scrub: replace flagged action-oriented fields with healthy,
        spec-aligned guidance so no manipulative instruction can reach the user."""
        flagged = {str(f).strip().lower() for f in (flagged_fields or [])}

        def hit(name: str) -> bool:
            # Match a field if the validator named it (or any dotted child of it), or if
            # nothing specific was named (be safe and scrub all action fields).
            if not flagged:
                return True
            return any(name == f or f.startswith(name + ".") or f == name.split(".")[0] for f in flagged)

        if hit("how_to_do"):
            advice["how_to_do"] = [self._SAFE_DO,
                                   "Notice whether they also put in effort over time.",
                                   "Keep being yourself rather than performing a personality."]
        if hit("energy_balance"):
            eb = advice.get("energy_balance", {})
            eb["assessment"] = ("If you're doing more of the initiating, simply match their natural "
                                "level of effort. That's healthy self-respect and reciprocity — not a tactic.")
            advice["energy_balance"] = eb
        if hit("next_move"):
            nm = advice.get("next_move", {})
            nm["action"] = self._SAFE_ACTION
            nm["one_thing_to_do"] = self._SAFE_DO
            nm["one_thing_to_avoid"] = self._SAFE_AVOID
            if not nm.get("one_example"):
                nm["one_example"] = "I saw this and thought of you — made me laugh."
            advice["next_move"] = nm
        if hit("encouragement"):
            advice["encouragement"] = self._SAFE_ENCOURAGE
        if hit("things_to_say"):
            # Drop any example whose rationale claims to engineer attraction; keep the rest.
            kept = [ex for ex in advice.get("things_to_say", [])
                    if not any(w in (ex.get("why", "") + ex.get("line", "")).lower()
                               for w in ("chase", "miss you", "jealous", "unavailable", "wonder where"))]
            advice["things_to_say"] = kept or [
                {"line": "I'm grabbing coffee after class — want to join?",
                 "why": "It's clear about your interest while staying simple and low-pressure."}
            ]
        return advice

    # ── Internals ──

    def _accumulate_metrics(self, text: str, audio_bytes: Optional[bytes], src_ext: str) -> None:
        seg = analyze_audio(audio_bytes or b"", text, src_ext=src_ext)
        self._agg.duration_seconds += seg.duration_seconds
        self._agg.word_count += seg.word_count
        self._agg.filler_count += seg.filler_count
        self._agg.hedging_count += seg.hedging_count
        self._agg.stumble_count += seg.stumble_count
        self._agg.long_pause_count += seg.long_pause_count
        self._agg.total_pause_seconds += seg.total_pause_seconds
        self._agg.filler_words_found = sorted(
            set(self._agg.filler_words_found) | set(seg.filler_words_found)
        )

    def _finalize_metrics(self) -> None:
        dur = self._agg.duration_seconds
        if dur >= 1.0 and self._agg.word_count > 0:
            self._agg.words_per_minute = round(self._agg.word_count / (dur / 60.0), 1)
            self._agg.filler_rate_per_min = round(self._agg.filler_count / (dur / 60.0), 1)
        elif self._agg.word_count > 0 and self._agg.words_per_minute == 0:
            self._agg.words_per_minute = 140.0
        self._agg.pace_verdict = _pace_verdict(self._agg.words_per_minute)

    def _transcript_text(self) -> str:
        lines = []
        for e in self._transcript:
            label = "You" if e.get("role") == "user" else "Them"
            lines.append(f"{label}: {e.get('text','')}")
        return "\n".join(lines)

    def _parse(self, raw: str) -> dict:
        return _parse_json(raw)


def _parse_json(raw: str) -> dict:
    """Best-effort JSON extraction from a model response (handles code fences / prose)."""
    text = (raw or "").strip()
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
        s, e = text.find("{"), text.rfind("}") + 1
        if s >= 0 and e > s:
            try:
                return json.loads(text[s:e])
            except json.JSONDecodeError:
                pass
    return {}


def list_social_scenarios() -> list[dict]:
    """Return the scenario catalog for the frontend picker."""
    return [
        {"key": k, "title": v["title"], "context": v["setting"]}
        for k, v in SOCIAL_SCENARIOS.items()
    ]
