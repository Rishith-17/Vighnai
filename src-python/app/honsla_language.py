"""Server-owned Honsla language and provider routing.

The frontend submits a stable language ID rather than a provider code.  This
module is the single boundary that validates the ID and selects the matching
Sarvam STT code and text-generation/report provider.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.config import settings

TextProvider = Literal["bedrock", "sarvam"]


class HonslaLanguageError(ValueError):
    """Raised before an unrecognised language can reach an external provider."""


@dataclass(frozen=True)
class HonslaLanguage:
    id: str
    display_name: str
    sarvam_stt_code: str
    text_provider: TextProvider
    pronunciation_eligible: bool = False


_LANGUAGE_DEFINITIONS: dict[str, HonslaLanguage] = {
    "english": HonslaLanguage("english", "English", "en-IN", "bedrock", True),
    "hindi": HonslaLanguage("hindi", "Hindi", "hi-IN", "sarvam"),
    "tamil": HonslaLanguage("tamil", "Tamil", "ta-IN", "sarvam"),
    "telugu": HonslaLanguage("telugu", "Telugu", "te-IN", "sarvam"),
    "bengali": HonslaLanguage("bengali", "Bengali", "bn-IN", "sarvam"),
    "marathi": HonslaLanguage("marathi", "Marathi", "mr-IN", "sarvam"),
    "gujarati": HonslaLanguage("gujarati", "Gujarati", "gu-IN", "sarvam"),
    "kannada": HonslaLanguage("kannada", "Kannada", "kn-IN", "sarvam"),
    "malayalam": HonslaLanguage("malayalam", "Malayalam", "ml-IN", "sarvam"),
    "punjabi": HonslaLanguage("punjabi", "Punjabi", "pa-IN", "sarvam"),
    "urdu": HonslaLanguage("urdu", "Urdu", "ur-IN", "sarvam"),
}


def language_catalog() -> tuple[HonslaLanguage, ...]:
    """Return the configured catalog in deterministic display order."""
    enabled_ids = [item.strip().lower() for item in settings.honsla_enabled_languages.split(",") if item.strip()]
    missing = [language_id for language_id in enabled_ids if language_id not in _LANGUAGE_DEFINITIONS]
    if missing:
        raise RuntimeError(f"Honsla has unsupported configured language IDs: {', '.join(missing)}")
    return tuple(_LANGUAGE_DEFINITIONS[language_id] for language_id in enabled_ids)


def validate_language(language_id: str) -> HonslaLanguage:
    normalized = str(language_id or "").strip().lower()
    for language in language_catalog():
        if language.id == normalized:
            return language
    raise HonslaLanguageError("Selected rehearsal language is unavailable.")


def public_language_catalog() -> list[dict[str, str]]:
    """Safe metadata returned to the setup screen; no provider secrets leak."""
    return [
        {"id": language.id, "display_name": language.display_name}
        for language in language_catalog()
    ]
