"""
Group Discussion (GD) Engine.

A realistic placement/MBA-style group discussion: the user speaks against a
panel of 2-3 distinct AI participants who open the discussion, argue, build on
each other, interrupt, and can dominate. The user has to ENTER the discussion,
hold their point under cross-talk, reference others, and ideally summarise.

At the end the user gets a placement-style GD evaluation (content, assertiveness,
communication, listening/reference, and overall contribution) — scored honestly,
so doing well here transfers to a real GD.

Modelled on the Social (Mehfil) engine, extended for MULTIPLE simultaneous
participants. Owner-scoped persistence and scoring are shared infrastructure.
"""

from __future__ import annotations

import random
import re
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session as DBSession

from app.llm_client import LLMClient, ConversationContext
from app.repositories import SessionRepository, require_report_eligibility
from app.engines.strict_scorer import StrictScorer, StrictScore
from app.speech_analysis import analyze_audio, SpeechMetrics, _pace_verdict


# ── Topic library ──
# A spread of the topic types real GDs use: abstract, factual/knowledge,
# opinion/social, case-based, and current-affairs style.
GD_TOPICS: dict[str, dict] = {
    "wfh": {
        "title": "Is work from home better than working from office?",
        "type": "Opinion",
        "framing": "A balanced debate topic. There are strong points on both sides — productivity, culture, cost, work-life balance.",
    },
    "ai_jobs": {
        "title": "Will AI create more jobs than it destroys?",
        "type": "Current affairs",
        "framing": "A current, contested topic. Expect claims about automation, new roles, reskilling, and inequality.",
    },
    "social_media": {
        "title": "Is social media doing more harm than good to society?",
        "type": "Social",
        "framing": "A social-impact debate: mental health, misinformation, connectivity, business, and youth.",
    },
    "startups_vs_job": {
        "title": "Should fresh graduates start a startup or take a job first?",
        "type": "Opinion",
        "framing": "A career-choice debate relevant to students: risk, experience, learning, financial security.",
    },
    "online_education": {
        "title": "Has online education failed to replace the classroom?",
        "type": "Social",
        "framing": "Weigh access and scale against engagement, discipline, and the human element of classrooms.",
    },
    "money_happiness": {
        "title": "Can money buy happiness?",
        "type": "Abstract",
        "framing": "An abstract topic — reward creativity and structure, not just facts. Personal angles are welcome.",
    },
    "ev_india": {
        "title": "Are electric vehicles really the answer to India's pollution problem?",
        "type": "Case / factual",
        "framing": "A factual-leaning topic: charging infrastructure, grid source, cost, and adoption realities.",
    },
    "case_layoffs": {
        "title": "A profitable company announces mass layoffs to please investors. Justified?",
        "type": "Case study",
        "framing": "A case/ethics topic — expect stakeholder arguments: shareholders, employees, long-term brand.",
    },
}


# ── Panel participants ──
# Each archetype gives the AI participant a distinct, realistic GD personality so
# the user must adapt: enter against a dominator, counter a challenger, build with
# a collaborator. Names are a deliberate mix of genders.
GD_PARTICIPANT_ARCHETYPES: list[dict] = [
    {
        "key": "leader",
        "trait": "a confident natural leader who tries to structure the discussion, sets the agenda, and speaks early and often",
        "style": "assertive, organised, says things like 'let's look at this in two parts' and invites or talks over others",
    },
    {
        "key": "data",
        "trait": "an analytical, data-driven participant who backs points with facts, numbers, and concrete examples",
        "style": "measured and factual, references studies, statistics, and real cases",
    },
    {
        "key": "challenger",
        "trait": "a sharp devil's advocate who challenges weak points and pushes back on generalisations",
        "style": "direct and probing, asks 'but what about…', counters claims, rarely agrees easily",
    },
    {
        "key": "connector",
        "trait": "a collaborative participant who builds on others' points and brings quieter voices in",
        "style": "warm and inclusive, says 'building on what X said…', synthesises, keeps it civil",
    },
    {
        "key": "dominator",
        "trait": "an over-eager participant who interrupts, repeats points loudly, and is hard to get a word in against",
        "style": "high energy, cuts in, dominates airtime — the user must assert to enter",
    },
    {
        "key": "quiet_sharp",
        "trait": "a reserved participant who speaks less but makes a strong, well-aimed point when they do",
        "style": "concise and thoughtful, enters occasionally with a crisp, high-value contribution",
    },
]

GD_NAMES = ["Aarav", "Priya", "Rohan", "Ananya", "Vikram", "Sneha", "Karthik", "Meera", "Arjun", "Divya"]


GD_SYSTEM_PROMPT = """You are simulating a REALISTIC GROUP DISCUSSION (GD) of the kind used in campus placements and MBA admissions, so the user can practise. You control EVERY panel participant except the user. You are NOT an AI or a coach here — you ARE these people in a live discussion.

TOPIC: {topic}
TOPIC TYPE: {topic_type}
CONTEXT: {framing}

THE PANEL (you play all of these, the user is a separate participant):
{panel_block}

HOW TO RUN THE DISCUSSION:
- Each time it is your turn, output the reactions of ONE to THREE panel participants — NOT all of them every time. Choose who would realistically speak next.
- Format every line EXACTLY as `Name: what they say` on its own line. Use only the exact names above. No narration, no stage directions, no asterisks.
- Keep each participant's line short and spoken, like real GD speech: 1-3 sentences.
- Make them behave like their personality: the leader structures and may talk over others, the challenger counters, the connector builds on points, the dominator interrupts, the data person cites specifics.
- They should react to what the USER just said — agree, disagree, build on it, or challenge it — and also to each other. Reference people by name sometimes ("I disagree with Rohan…").
- Do NOT hand the user the floor politely every time. In a real GD you have to EARN airtime. Sometimes the panel runs ahead and the user must cut in.
- Keep it civil and professional — heated is fine, never abusive, never explicit.
- Stay fully in character. NEVER break character, never mention AI/practice/coaching, never evaluate the user.

DIFFICULTY: {difficulty}/5
- 1-2: friendly, they leave clear openings for the user and stay on-topic.
- 3: realistic — some cross-talk, the user must pick moments to enter.
- 4: competitive — participants dominate more, interrupt, and challenge the user's points.
- 5: high-pressure — fast, assertive, overlapping; the user must fight to enter and defend points.

Begin and continue as the panel."""


def list_gd_topics() -> list[dict]:
    return [
        {"key": key, "title": value["title"], "type": value["type"], "context": value["framing"]}
        for key, value in GD_TOPICS.items()
    ]


class GroupDiscussionEngine:
    """Multi-participant group-discussion roleplay with a placement-style report."""

    MINIMUM_TURNS = 4

    def __init__(self, db: DBSession | object, llm: Optional[LLMClient] = None):
        self.persistence = None if isinstance(db, DBSession) else db
        self.db: DBSession | None = db if isinstance(db, DBSession) else getattr(db, "scorer_db", None)
        self.llm = llm or LLMClient()

        self._difficulty: int = 3
        self._session_id: Optional[int | str] = None
        self._topic_key: str = ""
        self._topic: dict = {}
        self._participants: list[dict] = []
        self._context: Optional[ConversationContext] = None
        self._transcript: list[dict] = []
        self._agg = SpeechMetrics()

    @property
    def session_id(self) -> Optional[int | str]:
        return self._session_id

    # ── Lifecycle ──

    def start_discussion(self, topic: str = "wfh", difficulty: int = 3) -> dict:
        """Begin a GD: pick the panel, seed the opening statements."""
        self._topic_key = topic if topic in GD_TOPICS else "wfh"
        self._topic = GD_TOPICS[self._topic_key]
        self._difficulty = max(1, min(5, int(difficulty)))

        count = 3 if self._difficulty >= 3 else 2
        archetypes = random.sample(GD_PARTICIPANT_ARCHETYPES, k=count)
        names = random.sample(GD_NAMES, k=count)
        self._participants = [
            {"name": names[i], "key": archetypes[i]["key"], "trait": archetypes[i]["trait"], "style": archetypes[i]["style"]}
            for i in range(count)
        ]

        panel_block = "\n".join(
            f"- {p['name']}: {p['trait']}. Speaking style: {p['style']}." for p in self._participants
        )
        system_prompt = GD_SYSTEM_PROMPT.format(
            topic=self._topic["title"],
            topic_type=self._topic["type"],
            framing=self._topic["framing"],
            panel_block=panel_block,
            difficulty=self._difficulty,
        )
        self._context = ConversationContext(system_prompt=system_prompt)

        # Seed the opening: the panel kicks off the discussion before the user enters.
        opening_raw = self.llm.chat(
            self._context,
            "[The moderator has just announced the topic. Two participants open the discussion now with their initial stance. Output their lines.]",
        )
        opening_lines = self._parse_panel(opening_raw)
        if not opening_lines:
            # Deterministic fallback so a session always starts.
            first = self._participants[0]["name"]
            opening_lines = [{"speaker": first, "text": f"I'll start — on '{self._topic['title']}', my initial view is that we should weigh both sides before concluding."}]
        for line in opening_lines:
            self._transcript.append({
                "role": "assistant", "speaker": line["speaker"], "text": line["text"],
                "timestamp": datetime.utcnow().isoformat(),
            })

        title = f"GD: {self._topic['title']}"
        if self.persistence is not None:
            self._session_id = self.persistence.create(
                title=title, difficulty=self._difficulty, state=self.snapshot()
            )
        else:
            self._session_id = SessionRepository.create(
                self.db, session_type="group_discussion", topic=title, difficulty_level=self._difficulty
            ).id

        return {
            "session_id": self._session_id,
            "topic": self._topic["title"],
            "topic_key": self._topic_key,
            "topic_type": self._topic["type"],
            "participants": [{"name": p["name"], "role": p["key"]} for p in self._participants],
            "opening_panel": opening_lines,
            "objective": "Enter the discussion, make clear points, respond to others by name, and try to summarise near the end.",
        }

    def send_message(self, user_text: str, audio_bytes: Optional[bytes] = None, src_ext: str = "webm") -> dict:
        """Add the user's contribution and return the panel's reaction (1-3 speakers)."""
        if not self._context:
            raise RuntimeError("Discussion not started.")

        self._transcript.append({
            "role": "user", "speaker": "You", "text": user_text,
            "timestamp": datetime.utcnow().isoformat(),
        })
        self._accumulate_metrics(user_text, audio_bytes, src_ext)

        reply_raw = self.llm.chat(self._context, user_text)
        panel = self._parse_panel(reply_raw)
        if not panel:
            fallback = random.choice(self._participants)["name"]
            panel = [{"speaker": fallback, "text": "That's a fair point — though I'd push back on part of it."}]

        for line in panel:
            self._transcript.append({
                "role": "assistant", "speaker": line["speaker"], "text": line["text"],
                "timestamp": datetime.utcnow().isoformat(),
            })

        return {
            "panel": panel,
            "response_text": " ".join(f"{l['speaker']}: {l['text']}" for l in panel),
            "turn_count": len([t for t in self._transcript if t["role"] == "user"]),
        }

    def snapshot(self) -> dict:
        context = self._context or ConversationContext(system_prompt="")
        return {
            "schema_version": 1,
            "mode_kind": "group_discussion",
            "topic_key": self._topic_key,
            "difficulty": self._difficulty,
            "participants": list(self._participants),
            "metrics": self._agg.to_dict(),
            "system_prompt": context.system_prompt,
            "context_messages": [
                {"role": message.role, "content": message.content}
                for message in context.messages
            ],
            "transcript": list(self._transcript),
        }

    @classmethod
    def rehydrate(cls, persistence: object, session_id: str | int, llm: Optional[LLMClient] = None) -> "GroupDiscussionEngine":
        from app.llm_client import Message

        snapshot = persistence.load(session_id)
        state = snapshot.state
        engine = cls(persistence, llm=llm)
        engine._session_id = snapshot.session_id
        engine._topic_key = str(state.get("topic_key") or "wfh")
        engine._topic = GD_TOPICS.get(engine._topic_key, GD_TOPICS["wfh"])
        engine._difficulty = int(state.get("difficulty") or 3)
        engine._participants = [dict(p) for p in state.get("participants") or []]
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

    # ── Finalisation ──

    def end(self) -> dict:
        self._finalize_metrics()
        metrics = self._agg.to_dict()
        duration = float(metrics.get("duration_seconds") or 0.0)

        if self.persistence is None:
            require_report_eligibility(
                self._transcript, speaking_duration_seconds=duration, minimum_turns=self.MINIMUM_TURNS
            )
            report = self._score_report(metrics)
            if self._session_id:
                SessionRepository.complete(
                    self.db, self._session_id, self._transcript,
                    speaking_duration_seconds=duration, minimum_turns=self.MINIMUM_TURNS,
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
                checkpoint_state = self.snapshot()
                checkpoint_state["finalization_status"] = "processing"
                checkpoint_state["finalization_payload"] = report
                self.persistence.checkpoint_finalization(self._session_id, claim, checkpoint_state)
            stored = self.persistence.finalize(
                self._session_id, claim, self.snapshot(), report,
                transcript=self._transcript, minimum_turns=self.MINIMUM_TURNS,
                speaking_duration_seconds=duration,
            )
            return {**stored, "transcript": self._transcript}
        except Exception:
            self.persistence.release_finalization(self._session_id, claim)
            raise

    def abandon(self) -> dict:
        if not self._session_id:
            raise RuntimeError("Discussion not started.")
        if self.persistence is None:
            session = SessionRepository.abandon(self.db, self._session_id, self._transcript)
            return {"session_id": self._session_id, "status": session.status if session else "abandoned", "report": None}
        return self.persistence.abandon(self._session_id)

    def _score_report(self, metrics: dict) -> dict:
        score: StrictScore = StrictScorer(
            self.persistence.scorer_db if self.persistence is not None else self.db,
            self.llm,
        ).score_group_discussion(
            session_id=self._session_id,
            topic=self._topic.get("title", "A group discussion"),
            transcript_text=self._transcript_text(),
            metrics_block=self._agg.summary_for_prompt(),
            metrics=metrics,
            persist=self.persistence is None,
        )
        return {
            "session_id": str(self._session_id),
            "mode": "group_discussion",
            "overall_score": score.overall_score,
            "category_scores": score.category_scores,
            "top_actions": score.top_actions,
            "strengths": score.strengths,
            "green_flags": score.green_flags,
            "red_flags": score.red_flags,
            "confidence_note": score.confidence_note,
            "summary": score.summary,
            "metrics": score.metrics,
            "moments": score.moments,
            "objective_met": score.objective_met,
            "skills": score.skills,
            "real_life_challenge": score.real_life_challenge,
            "topic": self._topic.get("title", ""),
        }

    # ── Internals ──

    def _parse_panel(self, raw: str) -> list[dict]:
        """Parse a panel reply into [{speaker, text}]. Robust to prose/labels."""
        text = (raw or "").strip()
        if not text:
            return []
        names = {p["name"].lower(): p["name"] for p in self._participants}
        lines: list[dict] = []
        for rawline in text.split("\n"):
            line = rawline.strip().lstrip("-*•").strip()
            if not line:
                continue
            match = re.match(r"^([A-Za-z][A-Za-z .'-]{0,30}?)\s*[:\-–]\s*(.+)$", line)
            if match:
                candidate = match.group(1).strip().lower()
                if candidate in names:
                    body = match.group(2).strip().strip('"')
                    if body:
                        lines.append({"speaker": names[candidate], "text": body})
                    continue
            # A continuation line for the previous speaker.
            if lines:
                lines[-1]["text"] = (lines[-1]["text"] + " " + line).strip()
        # Cap to at most 3 panel turns per exchange.
        return lines[:3]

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
            if e.get("role") == "user":
                label = "You"
            else:
                label = str(e.get("speaker") or "Participant")
            lines.append(f"{label}: {e.get('text', '')}")
        return "\n".join(lines)
