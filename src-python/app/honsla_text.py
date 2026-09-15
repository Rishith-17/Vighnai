"""Language-routed Honsla script and report generation."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

from app.config import settings
from app.honsla_language import HonslaLanguage
from app.llm_client import LLMClient
from app.sarvam_client import SarvamClient


class HonslaTextError(RuntimeError):
    """A text provider response could not safely produce Honsla output."""


@dataclass(frozen=True)
class EventBrief:
    stage_format: str
    event_title: str
    audience: str
    occasion: str
    desired_duration_minutes: int
    tone: str
    required_details: str
    guests: list[dict[str, str]]
    speaker_assignments: list[dict[str, str]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage_format": self.stage_format,
            "event_title": self.event_title,
            "audience": self.audience,
            "occasion": self.occasion,
            "desired_duration_minutes": self.desired_duration_minutes,
            "tone": self.tone,
            "required_details": self.required_details,
            "guests": [dict(guest) for guest in self.guests],
            "speaker_assignments": [dict(assignment) for assignment in self.speaker_assignments],
        }


def _json_object(raw: str) -> dict[str, Any]:
    text = str(raw or "").strip()
    if text.startswith("```json"):
        text = text[7:]
    if text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    text = text.strip()
    try:
        result = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}") + 1
        if start < 0 or end <= start:
            raise HonslaTextError("The writing service returned an invalid response.")
        try:
            result = json.loads(text[start:end])
        except json.JSONDecodeError as exc:
            raise HonslaTextError("The writing service returned an invalid response.") from exc
    if not isinstance(result, dict):
        raise HonslaTextError("The writing service returned an invalid response.")
    return result


def _string_list(value: Any, limit: int = 5) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip()[:240] for item in value if str(item).strip()][:limit]


class HonslaTextService:
    def __init__(self, *, bedrock: LLMClient | None = None, sarvam: SarvamClient | None = None):
        self.bedrock = bedrock or LLMClient()
        self.sarvam = sarvam or SarvamClient()

    async def _complete(self, language: HonslaLanguage, system: str, prompt: str, max_tokens: int) -> str:
        if language.text_provider == "bedrock":
            return await asyncio.to_thread(
                self.bedrock.single_prompt,
                prompt,
                system,
                max_tokens,
                0.35,
            )
        return await self.sarvam.chat_complete(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            max_tokens=max_tokens,
            temperature=0.35,
            response_format={"type": "json_object"},
            disable_reasoning=True,
        )

    async def generate_script(self, *, language: HonslaLanguage, brief: EventBrief) -> dict[str, Any]:
        guests = json.dumps(brief.guests, ensure_ascii=False) if brief.guests else "(none supplied)"
        speakers = json.dumps(brief.speaker_assignments, ensure_ascii=False) if brief.speaker_assignments else "(single speaker)"
        prompt = f"""Write a ready-to-rehearse {brief.stage_format} script.
Language: {language.display_name}. Write all output in that language.
Event title: {brief.event_title}
Audience: {brief.audience}
Occasion: {brief.occasion}
Target length: {brief.desired_duration_minutes} minute(s)
Tone: {brief.tone}
Required details and custom instructions: {brief.required_details or '(none)'}
Named guests (use supplied spellings and details exactly; do not invent guests): {guests}
Speaker assignments: {speakers}

If speaker assignments are supplied, create a clearly labelled multi-speaker script. Prefix every spoken block with "[Speaker name — role]" and give each named speaker only the responsibilities supplied for them. Include natural hand-offs between speakers. If no assignments are supplied, write one continuous host/speaker script.

Return only JSON with: script (spoken prose), delivery_tips (3 concise strings), and outline (opening/body/closing strings). Do not invent factual claims, guest names, titles, or announcements that are not supplied."""
        raw = await self._complete(
            language,
            "You are a careful stage speechwriter. Return only valid JSON.",
            prompt,
            2200,
        )
        data = _json_object(raw)
        script = str(data.get("script") or "").strip()
        if not script:
            raise HonslaTextError("The writing service did not generate a usable script.")
        if len(script.encode("utf-8")) > settings.honsla_max_script_bytes:
            raise HonslaTextError(
                f"Generated script exceeds the configured {settings.honsla_max_script_bytes}-byte UTF-8 limit."
            )
        outline = data.get("outline") if isinstance(data.get("outline"), dict) else {}
        return {
            "script": script,
            "delivery_tips": _string_list(data.get("delivery_tips"), 4),
            "outline": {key: str(outline.get(key) or "").strip()[:500] for key in ("opening", "body", "closing")},
            "provider": language.text_provider,
            "report_language": language.id,
        }

    async def evaluate_report(
        self,
        *,
        language: HonslaLanguage,
        stage_format: str,
        practice_path: str,
        transcript: str,
        script: str,
        metrics: dict[str, Any],
        pronunciation_evidence: dict[str, Any],
    ) -> dict[str, Any]:
        prompt = f"""Evaluate this completed stage-performance rehearsal.
Output language: {language.display_name}. Stage format: {stage_format}. Practice path: {practice_path}.

Canonical spoken transcript:\n{transcript[:30000]}

Reference script (may be empty; natural paraphrasing is allowed):\n{script[:30000] or '(none)'}

Measured audio metrics (use only for pace, pauses, and fillers):\n{json.dumps(metrics, ensure_ascii=False)}

Pronunciation evidence (optional English-only evidence; never invent it):\n{json.dumps(pronunciation_evidence, ensure_ascii=False)}

Return only JSON with these fields: summary, strengths (1-3 strings), delivery_feedback (1-4 strings), improvement_guidance (exactly 3 practical strings), stage_format_feedback (1-3 strings), stronger_lines (up to 3 objects with original, suggestion, reason), category_scores (object with structure, clarity, delivery, engagement as 0-100 numbers or null), confidence_note. Ground all feedback in the transcript and measured evidence. Do not claim visual assessment."""
        raw = await self._complete(
            language,
            "You are a rigorous but supportive stage-performance coach. Return only valid JSON.",
            prompt,
            2400,
        )
        data = _json_object(raw)
        allowed_scores = ("structure", "clarity", "delivery", "engagement")
        scores: dict[str, float | None] = {}
        raw_scores = data.get("category_scores") if isinstance(data.get("category_scores"), dict) else {}
        for key in allowed_scores:
            value = raw_scores.get(key)
            try:
                scores[key] = round(max(0.0, min(100.0, float(value))), 1) if value is not None else None
            except (TypeError, ValueError):
                scores[key] = None
        lines = []
        for item in data.get("stronger_lines") if isinstance(data.get("stronger_lines"), list) else []:
            if isinstance(item, dict):
                lines.append({key: str(item.get(key) or "").strip()[:240] for key in ("original", "suggestion", "reason")})
        return {
            "summary": str(data.get("summary") or "").strip()[:800],
            "strengths": _string_list(data.get("strengths"), 3),
            "delivery_feedback": _string_list(data.get("delivery_feedback"), 4),
            "improvement_guidance": _string_list(data.get("improvement_guidance"), 3),
            "stage_format_feedback": _string_list(data.get("stage_format_feedback"), 3),
            "stronger_lines": lines[:3],
            "category_scores": scores,
            "confidence_note": str(data.get("confidence_note") or "").strip()[:300],
            "provider": language.text_provider,
            "report_language": language.id,
        }
