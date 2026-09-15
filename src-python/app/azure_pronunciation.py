"""Azure Speech pronunciation assessment without changing canonical STT."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from app.audio_normalization import normalized_pcm_wav
from app.config import settings

PROVIDER = "azure_speech"


def unavailable_pronunciation(reason: str = "unavailable") -> dict[str, Any]:
    """Return the stable fail-soft schema without leaking provider details."""
    return {
        "status": "unavailable",
        # Provider-native names remain for backend scoring compatibility; the
        # normalized aliases are the public API contract used by the client.
        "Accuracy": None,
        "Fluency": None,
        "Prosody": None,
        "PronScore": None,
        "accuracy_score": None,
        "fluency_score": None,
        "prosody_score": None,
        "pronunciation_score": None,
        "azure_recognition_text": "",
        "assessed_word_count": 0,
        "assessed_phoneme_count": 0,
        "assessed_duration_seconds": 0.0,
        "included_sections": [],
        "excluded_sections": [],
        "difficult_words": [],
        "locale": settings.azure_speech_locale,
        "provider": PROVIDER,
        "reason": reason,
    }


def _score(value: Any) -> float | None:
    try:
        return round(max(0.0, min(100.0, float(value))), 1)
    except (TypeError, ValueError):
        return None


def _ticks_to_seconds(value: Any) -> float:
    try:
        return max(0.0, float(value or 0) / 10_000_000.0)
    except (TypeError, ValueError):
        return 0.0


def _parse_results(raw_results: list[dict[str, Any]], locale: str) -> dict[str, Any]:
    """Normalize Azure SDK JSON into a bounded provider-independent schema."""
    words: list[dict[str, Any]] = []
    recognized: list[str] = []
    durations: list[float] = []
    top_level: list[tuple[dict[str, Any], float]] = []
    for payload in raw_results:
        nbest = payload.get("NBest") if isinstance(payload, dict) else None
        candidate = nbest[0] if isinstance(nbest, list) and nbest and isinstance(nbest[0], dict) else {}
        assessment = candidate.get("PronunciationAssessment") or {}
        phrase_duration = _ticks_to_seconds(candidate.get("Duration") or payload.get("Duration"))
        if isinstance(assessment, dict):
            top_level.append((assessment, phrase_duration))
        display = str(candidate.get("Display") or payload.get("DisplayText") or "").strip()
        if display:
            recognized.append(display)
        candidate_words = candidate.get("Words") or []
        if isinstance(candidate_words, list):
            words.extend(item for item in candidate_words if isinstance(item, dict))
        durations.append(phrase_duration)

    assessed_words = 0
    assessed_phonemes = 0
    difficult: list[dict[str, Any]] = []
    accuracy_total = 0.0
    accuracy_weight = 0
    for word in words:
        assessment = word.get("PronunciationAssessment") or {}
        phonemes = word.get("Phonemes") or []
        phoneme_count = len([p for p in phonemes if isinstance(p, dict)]) if isinstance(phonemes, list) else 0
        accuracy = _score(assessment.get("AccuracyScore")) if isinstance(assessment, dict) else None
        weight = phoneme_count or 1
        if accuracy is not None:
            accuracy_total += accuracy * weight
            accuracy_weight += weight
        assessed_words += 1
        assessed_phonemes += phoneme_count
        error_type = str(assessment.get("ErrorType") or "None") if isinstance(assessment, dict) else "None"
        if (accuracy is not None and accuracy < 70) or error_type.lower() not in {"", "none"}:
            difficult.append({
                "word": str(word.get("Word") or "")[:80],
                "accuracy": accuracy,
                "accuracy_score": accuracy,
                "error_type": error_type[:40],
                "phoneme_count": phoneme_count,
            })

    def weighted_top(name: str) -> float | None:
        total = 0.0
        weight_sum = 0.0
        for item, duration in top_level:
            score = _score(item.get(name))
            if score is None:
                continue
            weight = duration if duration > 0 else 1.0
            total += score * weight
            weight_sum += weight
        return round(total / weight_sum, 1) if weight_sum else None

    accuracy_score = round(accuracy_total / accuracy_weight, 1) if accuracy_weight else weighted_top("AccuracyScore")
    fluency = weighted_top("FluencyScore")
    prosody = weighted_top("ProsodyScore")
    pron_score = weighted_top("PronScore")
    if not raw_results or all(value is None for value in (accuracy_score, fluency, prosody, pron_score)):
        return unavailable_pronunciation("no_assessment")
    pronunciation_score = pron_score if pron_score is not None else accuracy_score
    return {
        "status": "available",
        "Accuracy": accuracy_score,
        "Fluency": fluency,
        "Prosody": prosody,
        "PronScore": pronunciation_score,
        "accuracy_score": accuracy_score,
        "fluency_score": fluency,
        "prosody_score": prosody,
        "pronunciation_score": pronunciation_score,
        "azure_recognition_text": " ".join(recognized)[:8000],
        "assessed_word_count": assessed_words,
        "assessed_phoneme_count": assessed_phonemes,
        "assessed_duration_seconds": round(sum(durations), 2),
        "included_sections": [],
        "excluded_sections": [],
        "difficult_words": difficult[:20],
        "locale": locale,
        "provider": PROVIDER,
    }


def assess_wav_file(wav_path: str) -> dict[str, Any]:
    """Run continuous UNSCRIPTED pronunciation assessment on one WAV file."""
    if not settings.azure_speech_key:
        return unavailable_pronunciation("credentials_absent")
    try:
        import azure.cognitiveservices.speech as speechsdk  # type: ignore
    except ImportError:
        return unavailable_pronunciation("sdk_unavailable")

    try:
        if settings.azure_speech_endpoint:
            speech_config = speechsdk.SpeechConfig(
                subscription=settings.azure_speech_key,
                endpoint=settings.azure_speech_endpoint,
            )
        else:
            speech_config = speechsdk.SpeechConfig(
                subscription=settings.azure_speech_key,
                region=settings.azure_speech_region,
            )
        speech_config.speech_recognition_language = settings.azure_speech_locale
        audio_config = speechsdk.audio.AudioConfig(filename=wav_path)
        recognizer = speechsdk.SpeechRecognizer(speech_config=speech_config, audio_config=audio_config)
        pronunciation_config = speechsdk.PronunciationAssessmentConfig(
            reference_text="",
            grading_system=speechsdk.PronunciationAssessmentGradingSystem.HundredMark,
            granularity=speechsdk.PronunciationAssessmentGranularity.Phoneme,
            enable_miscue=False,
        )
        pronunciation_config.enable_prosody_assessment()
        pronunciation_config.apply_to(recognizer)

        finished = threading.Event()
        raw_results: list[dict[str, Any]] = []

        def recognized(event: Any) -> None:
            result = getattr(event, "result", None)
            if result is None:
                return
            reason = getattr(result, "reason", None)
            recognized_reason = getattr(speechsdk.ResultReason, "RecognizedSpeech", None)
            if recognized_reason is not None and reason != recognized_reason:
                return
            raw = result.properties.get(
                speechsdk.PropertyId.SpeechServiceResponse_JsonResult
            )
            if raw:
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, dict):
                        raw_results.append(parsed)
                except (TypeError, json.JSONDecodeError):
                    return

        recognizer.recognized.connect(recognized)
        recognizer.session_stopped.connect(lambda _event: finished.set())
        recognizer.canceled.connect(lambda _event: finished.set())
        recognizer.start_continuous_recognition_async().get()
        completed = finished.wait(settings.azure_speech_timeout_seconds)
        recognizer.stop_continuous_recognition_async().get()
        if not completed:
            return unavailable_pronunciation("timeout")
        return _parse_results(raw_results, settings.azure_speech_locale)
    except Exception:
        return unavailable_pronunciation("provider_error")


def assess_audio(audio_bytes: bytes, src_ext: str) -> dict[str, Any]:
    """Normalize original audio and assess it, failing closed to unavailable."""
    if not settings.azure_speech_key:
        return unavailable_pronunciation("credentials_absent")
    try:
        with normalized_pcm_wav(
            audio_bytes,
            src_ext=src_ext,
            max_bytes=settings.fundamentals_max_audio_bytes,
            max_seconds=settings.fundamentals_max_audio_seconds,
            timeout_seconds=min(settings.azure_speech_timeout_seconds, 60.0),
        ) as wav_path:
            return assess_wav_file(wav_path)
    except Exception:
        return unavailable_pronunciation("conversion_error")


def aggregate_pronunciation(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Pure evidence-weighted aggregate; unavailable sections are excluded."""
    available = [dict(item) for item in items if item and item.get("status") == "available"]
    if not available:
        result = unavailable_pronunciation("no_available_sections")
        result["excluded_sections"] = [
            str(item.get("section_id")) for item in items if item and item.get("section_id")
        ]
        return result

    def weighted(field: str, weight_field: str, fallback_weight_field: str | None = None) -> float | None:
        total = 0.0
        weight_sum = 0.0
        for item in available:
            score = _score(item.get(field))
            if score is None:
                continue
            weight = float(item.get(weight_field) or 0.0)
            if weight <= 0 and fallback_weight_field:
                weight = float(item.get(fallback_weight_field) or 0.0)
            if weight <= 0:
                continue
            total += score * weight
            weight_sum += weight
        return round(total / weight_sum, 1) if weight_sum else None

    accuracy = weighted("Accuracy", "assessed_phoneme_count", "assessed_word_count")
    fluency = weighted("Fluency", "assessed_duration_seconds")
    prosody = weighted("Prosody", "assessed_duration_seconds")
    pron_score = weighted("PronScore", "assessed_phoneme_count", "assessed_word_count")
    pronunciation_score = pron_score if pron_score is not None else accuracy
    difficult: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in available:
        for word in item.get("difficult_words") or []:
            if not isinstance(word, dict):
                continue
            key = str(word.get("word") or "").strip().lower()
            if key and key not in seen:
                seen.add(key)
                normalized_word = dict(word)
                normalized_word["accuracy_score"] = _score(
                    word.get("accuracy_score", word.get("accuracy"))
                )
                normalized_word["section_id"] = item.get("section_id")
                difficult.append(normalized_word)
    included_sections = [
        str(item.get("section_id")) for item in available if item.get("section_id")
    ]
    excluded_sections = [
        str(item.get("section_id"))
        for item in items
        if item and item.get("status") != "available" and item.get("section_id")
    ]
    return {
        "status": "partial" if excluded_sections else "available",
        "Accuracy": accuracy,
        "Fluency": fluency,
        "Prosody": prosody,
        "PronScore": pronunciation_score,
        "accuracy_score": accuracy,
        "fluency_score": fluency,
        "prosody_score": prosody,
        "pronunciation_score": pronunciation_score,
        "azure_recognition_text": " ".join(
            str(item.get("azure_recognition_text") or "").strip() for item in available
        ).strip()[:16000],
        "assessed_word_count": sum(int(item.get("assessed_word_count") or 0) for item in available),
        "assessed_phoneme_count": sum(int(item.get("assessed_phoneme_count") or 0) for item in available),
        "assessed_duration_seconds": round(sum(float(item.get("assessed_duration_seconds") or 0.0) for item in available), 2),
        "included_sections": included_sections,
        "excluded_sections": excluded_sections,
        "difficult_words": difficult[:30],
        "locale": settings.azure_speech_locale,
        "provider": PROVIDER,
    }
