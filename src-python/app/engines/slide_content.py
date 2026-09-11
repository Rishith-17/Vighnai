"""
Slide Content Generator.

Generates presentation CONTENT ONLY (no .pptx file):
1. generate_deck(topic, num_slides, enrich) — a full deck outline from a topic:
   each slide has a title, bullet points, and a spoken speaker script.
2. generate_slide_script(slide, enrich) — a spoken script for one uploaded slide.

Faithful vs. enriched:
- enrich=False → stay strictly anchored to the given content/topic; do not
  invent facts beyond what's provided. The script matches the slide exactly.
- enrich=True  → add supporting context, examples, and framing beyond the
  bare slide content to make it richer.
"""

from __future__ import annotations

import json
from typing import Optional

from app.llm_client import LLMClient


DECK_PROMPT = """You are an expert presentation writer. Create presentation CONTENT for the topic below.

TOPIC: {topic}
NUMBER OF SLIDES: {num_slides}
MODE: {mode_instruction}

For each slide produce:
- a short, punchy title
- 3-5 concise bullet points
- a natural spoken "script" (2-4 sentences) the presenter can say for that slide

Return JSON:
{{
    "title": "overall presentation title",
    "slides": [
        {{
            "index": 1,
            "title": "slide title",
            "bullets": ["point 1", "point 2", "point 3"],
            "script": "what the presenter should say for this slide"
        }}
    ]
}}

Make the flow logical: opening/hook → body → strong closing. Keep it natural and speakable.
Return ONLY valid JSON with exactly {num_slides} slides."""


SLIDE_SCRIPT_PROMPT = """You are an expert speechwriter and presentation coach. Write a COMPLETE, ready-to-deliver spoken script for ONE slide that the presenter can read out loud almost word-for-word.

SLIDE TITLE: {title}
SLIDE BULLET POINTS / CONTENT:
{content}

MODE: {mode_instruction}

Write a rich, natural, engaging spoken script the presenter can actually present with. Requirements:
- Length: roughly 130-200 words (about 60-90 seconds of speaking) — substantial, NOT a 2-3 sentence summary.
- Structure it so it flows when spoken:
  1. A short lead-in that introduces what this slide is about.
  2. Explain EACH bullet point in 1-2 spoken sentences — give it meaning and context, don't just read the bullet.
  3. A closing line or a natural transition to the next idea.
- Sound like a confident human presenter talking to an audience — conversational but professional.
- Use connecting phrases ("Let's start with...", "Building on that...", "What this means is...", "Finally...").
- Write it as flowing spoken prose (you may use short paragraphs), NOT as bullet points.

Return JSON:
{{
    "title": "{title}",
    "script": "the full spoken script for this slide (130-200 words)",
    "delivery_tips": ["3-4 specific tips for delivering this slide well"]
}}

Return ONLY valid JSON."""


FAITHFUL_INSTRUCTION = (
    "FAITHFUL MODE — Stay strictly anchored to the provided content/topic. "
    "Do NOT invent facts, statistics, or claims that aren't implied by the input. "
    "The script must cover exactly the given points."
)
ENRICH_INSTRUCTION = (
    "ENRICH MODE — Expand on the content with helpful supporting context, "
    "examples, and framing to make it richer and more compelling, while staying "
    "on-topic and accurate."
)


class SlideContentGenerator:
    """Generates presentation content (deck outlines and per-slide scripts)."""

    def __init__(self, llm: Optional[LLMClient] = None):
        self.llm = llm or LLMClient()

    def generate_deck(self, topic: str, num_slides: int = 6, enrich: bool = False) -> dict:
        """Generate a full deck outline (content only) from a topic."""
        topic = (topic or "").strip()
        if not topic:
            raise ValueError("A topic is required to generate a deck.")

        num_slides = max(1, min(15, int(num_slides)))
        mode_instruction = ENRICH_INSTRUCTION if enrich else FAITHFUL_INSTRUCTION

        prompt = DECK_PROMPT.format(
            topic=topic,
            num_slides=num_slides,
            mode_instruction=mode_instruction,
        )

        raw = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are an expert presentation writer. Return only valid JSON.",
            max_tokens=2048,
            temperature=0.7 if enrich else 0.4,
        )
        data = self._parse(raw)

        slides = data.get("slides", [])
        # Normalize slide indices and shape
        normalized = []
        for i, s in enumerate(slides, start=1):
            normalized.append({
                "index": i,
                "title": (s.get("title") or f"Slide {i}").strip(),
                "bullets": [b for b in (s.get("bullets") or []) if b][:6],
                "script": (s.get("script") or "").strip(),
            })

        if not normalized:
            raise ValueError("Could not generate slide content. Please try a different topic.")

        return {
            "title": (data.get("title") or topic).strip(),
            "topic": topic,
            "enriched": enrich,
            "slide_count": len(normalized),
            "slides": normalized,
        }

    def generate_slide_script(
        self,
        title: str,
        bullets: Optional[list[str]] = None,
        text: str = "",
        enrich: bool = False,
    ) -> dict:
        """Generate a spoken script for a single slide (from its actual content)."""
        title = (title or "Slide").strip()
        content_lines = []
        if bullets:
            content_lines.extend(f"- {b}" for b in bullets if b)
        if text and not bullets:
            content_lines.append(text)
        content = "\n".join(content_lines) or "(no content provided)"

        # For a spoken SCRIPT we always want the model to elaborate on each
        # point (explain it, add context) so it's presentable — the difference
        # is only whether it may add supporting facts beyond the slide.
        if enrich:
            mode_instruction = (
                "ENRICH MODE — Elaborate on each point and add helpful supporting "
                "context, brief examples, and framing to make it compelling, while "
                "staying on-topic and factually reasonable."
            )
        else:
            mode_instruction = (
                "FAITHFUL MODE — Elaborate on and explain each of the slide's points "
                "so they're presentable, but do NOT invent specific statistics or "
                "claims that aren't implied by the slide. Add natural framing and "
                "transitions, not fabricated facts."
            )

        prompt = SLIDE_SCRIPT_PROMPT.format(
            title=title,
            content=content,
            mode_instruction=mode_instruction,
        )

        raw = self.llm.single_prompt(
            prompt=prompt,
            system_prompt="You are an expert speechwriter. Return only valid JSON.",
            max_tokens=1200,
            temperature=0.7,
        )
        data = self._parse(raw)

        return {
            "title": title,
            "script": (data.get("script") or "").strip(),
            "delivery_tips": [t for t in (data.get("delivery_tips") or []) if t][:4],
            "enriched": enrich,
        }

    def _parse(self, raw: str) -> dict:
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
        return {}
