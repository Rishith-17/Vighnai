from __future__ import annotations

import re
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from app.aadhar_persistence import (
    AadharPersistence,
    AadharPersistenceError,
    get_aadhar_persistence,
)
from app.aadhar_store import sha256_bytes
from app.azure_pronunciation import assess_audio, unavailable_pronunciation
from app.config import settings
from app.engines.fundamentals import FundamentalsEngine
from app.engines.strict_scorer import ScoreValidationError
from app.safe_logging import log_fundamentals
from app.speech_analysis import analyze_audio

router = APIRouter(prefix="/api/fundamentals", tags=["fundamentals"])
_active_engines: dict[object, FundamentalsEngine] = {}
_SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_SUPPORTED_AUDIO = {
    "webm": {"audio/webm", "video/webm"},
    "wav": {"audio/wav", "audio/x-wav", "audio/wave"},
    "mp3": {"audio/mpeg", "audio/mp3"},
    "m4a": {"audio/mp4", "audio/x-m4a"},
    "ogg": {"audio/ogg", "application/ogg"},
}


class VocabularyRecommendationRequest(BaseModel):
    source_type: Literal["transcript_replacement", "topic_term"]
    original_phrase: str = Field(default="", max_length=200)
    suggested_term: str = Field(min_length=1, max_length=100)
    simple_meaning: str = Field(min_length=1, max_length=300)
    relevance: str = Field(default="", max_length=400)
    topic_example: str = Field(min_length=1, max_length=500)
    usage_warning: str = Field(default="", max_length=300)


class VocabularyMasteryRequest(BaseModel):
    mastery_level: int = Field(ge=1, le=4)


def _cache_key(persistence: AadharPersistence, session_id: str | int) -> object:
    owner = persistence.owner_cache_key
    if owner is not None:
        return (owner, str(session_id))
    legacy = str(session_id)
    return int(legacy) if legacy.isdigit() else session_id


def _validated_session_id(value: str | int) -> str | int:
    candidate = str(value).strip()
    if not _SAFE_ID.fullmatch(candidate):
        raise HTTPException(status_code=404, detail="Fundamentals session not found.")
    return candidate


def _session_or_404(persistence: AadharPersistence, session_id: str | int):
    try:
        return persistence.load(_validated_session_id(session_id))
    except AadharPersistenceError as exc:
        if "not found" in str(exc).lower():
            raise HTTPException(status_code=404, detail="Fundamentals session not found.") from exc
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _validated_audio_type(audio: UploadFile) -> tuple[str, str]:
    filename = audio.filename or ""
    extension = Path(filename).suffix.lower().lstrip(".")
    content_type = (audio.content_type or "").split(";", 1)[0].strip().lower()
    if extension not in _SUPPORTED_AUDIO:
        raise HTTPException(status_code=400, detail="Unsupported audio file extension.")
    if content_type not in _SUPPORTED_AUDIO[extension]:
        raise HTTPException(status_code=400, detail="Unsupported or mismatched audio content type.")
    return filename, extension


@router.post("/start")
def start_fundamentals(persistence: AadharPersistence = Depends(get_aadhar_persistence)):
    engine = FundamentalsEngine(persistence)
    result = engine.start_session()
    _active_engines[_cache_key(persistence, result["session_id"])] = engine
    log_fundamentals("session_started", session_id=result["session_id"], status="active")
    return result


@router.post("/message")
async def fundamentals_message(
    audio: UploadFile = File(...),
    session_id: str = Form(...),
    client_section_id: Optional[str] = Form(default=None),
    persistence: AadharPersistence = Depends(get_aadhar_persistence),
):
    sid = _validated_session_id(session_id)
    session = _session_or_404(persistence, sid)
    if session.status != "active":
        raise HTTPException(status_code=409, detail="Fundamentals session is not active.")
    filename, src_ext = _validated_audio_type(audio)
    supplied_section_id = (client_section_id or "").strip()
    if supplied_section_id and not _SAFE_ID.fullmatch(supplied_section_id):
        raise HTTPException(status_code=422, detail="client_section_id must be 1-128 URL-safe identifier characters.")
    audio_bytes = await audio.read(settings.fundamentals_max_audio_bytes + 1)
    if len(audio_bytes) > settings.fundamentals_max_audio_bytes:
        raise HTTPException(status_code=413, detail="Audio upload exceeds the configured size limit.")
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file.")

    request_hash = sha256_bytes(audio_bytes)
    section_id = supplied_section_id or f"legacy-{request_hash[:32]}"
    try:
        claim = persistence.claim_section(sid, section_id, request_hash)
    except AadharPersistenceError as exc:
        detail = str(exc)
        status = 404 if "not found" in detail.lower() else 409
        raise HTTPException(status_code=status, detail=detail) from exc
    if claim.is_replay:
        replay = dict(claim.replay_response or {})
        replay["replayed"] = True
        replay["audio_base64"] = ""
        log_fundamentals("section_replayed", session_id=sid, client_section_id=section_id, status="completed")
        return replay

    try:
        from app.audio_transcribe import is_meaningful_utterance, transcribe_audio

        user_text = claim.checkpointed_transcript
        if user_text is None:
            user_text = await transcribe_audio(audio_bytes, filename)
            persistence.checkpoint_transcript(sid, claim, user_text)

        if not is_meaningful_utterance(user_text):
            result = persistence.complete_section(
                sid,
                claim,
                {},
                unavailable_pronunciation("no_meaningful_speech"),
                {"user_text": "", "response_text": "", "audio_base64": "", "recorded": False},
            )
            log_fundamentals("section_completed", session_id=sid, client_section_id=section_id, status="ignored")
            return result

        local_metrics = claim.checkpointed_local_metrics
        pronunciation = claim.checkpointed_pronunciation
        if local_metrics is None:
            local_metrics = analyze_audio(
                audio_bytes,
                user_text,
                src_ext=src_ext,
                max_seconds=settings.fundamentals_max_audio_seconds,
                timeout_seconds=min(settings.azure_speech_timeout_seconds, 60.0),
            ).to_dict()
            persistence.checkpoint_analysis(sid, claim, local_metrics, None)
        if pronunciation is None:
            pronunciation = assess_audio(audio_bytes, src_ext)
            persistence.checkpoint_analysis(sid, claim, None, pronunciation)
        result = persistence.complete_section(
            sid,
            claim,
            local_metrics,
            pronunciation,
            {"user_text": user_text, "response_text": "", "audio_base64": "", "recorded": True},
        )
        log_fundamentals("section_completed", session_id=sid, client_section_id=section_id, status="accepted")
        return result
    except HTTPException:
        persistence.release_section(sid, claim, "speech_service_error")
        log_fundamentals("section_failed", session_id=sid, client_section_id=section_id, status="retryable", error_code="speech_service_error")
        raise
    except Exception as exc:
        persistence.release_section(sid, claim, "processing_error")
        log_fundamentals("section_failed", session_id=sid, client_section_id=section_id, status="retryable", error_code="processing_error")
        if isinstance(exc, AadharPersistenceError):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise HTTPException(status_code=500, detail="Fundamentals section processing failed safely.") from exc


@router.post("/vocabulary")
def save_fundamentals_vocabulary(
    card: VocabularyRecommendationRequest,
    persistence: AadharPersistence = Depends(get_aadhar_persistence),
):
    payload = card.model_dump()
    if payload["source_type"] == "transcript_replacement" and not payload["original_phrase"].strip():
        raise HTTPException(status_code=422, detail="original_phrase is required for transcript replacements.")
    try:
        return persistence.save_vocabulary(
            word=payload["suggested_term"].strip(),
            context=payload["relevance"].strip() or payload["original_phrase"].strip(),
            definition=payload["simple_meaning"].strip(),
            example_usage=payload["topic_example"].strip(),
        )
    except AadharPersistenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/vocabulary")
def list_fundamentals_vocabulary(
    limit: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None),
    persistence: AadharPersistence = Depends(get_aadhar_persistence),
):
    return persistence.list_vocabulary(limit=limit, cursor=cursor)


@router.patch("/vocabulary/{vocabulary_id}/mastery")
def update_fundamentals_vocabulary_mastery(
    vocabulary_id: str,
    body: VocabularyMasteryRequest,
    persistence: AadharPersistence = Depends(get_aadhar_persistence),
):
    record = persistence.update_vocabulary_mastery(vocabulary_id, body.mastery_level)
    if record is None:
        raise HTTPException(status_code=404, detail="Vocabulary item not found.")
    return record


@router.get("/{session_id}/state")
def fundamentals_state(
    session_id: str,
    persistence: AadharPersistence = Depends(get_aadhar_persistence),
):
    snapshot = _session_or_404(persistence, session_id)
    return {
        "session_id": snapshot.session_id,
        "status": snapshot.status,
        "prompt": snapshot.topic,
        "transcript": snapshot.transcript,
        "metrics": snapshot.metrics,
        "pronunciation_assessment": snapshot.pronunciation,
        "section_count": len(snapshot.transcript),
        "report": snapshot.report,
    }


@router.post("/{session_id}/abandon")
def abandon_fundamentals(
    session_id: str,
    persistence: AadharPersistence = Depends(get_aadhar_persistence),
):
    sid = _validated_session_id(session_id)
    _session_or_404(persistence, sid)
    try:
        result = persistence.abandon(sid)
    except AadharPersistenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _active_engines.pop(_cache_key(persistence, sid), None)
    return result


@router.post("/{session_id}/finish")
def finish_fundamentals(
    session_id: str,
    persistence: AadharPersistence = Depends(get_aadhar_persistence),
):
    sid = _validated_session_id(session_id)
    _session_or_404(persistence, sid)
    key = _cache_key(persistence, sid)
    warm = _active_engines.get(key)
    try:
        engine = FundamentalsEngine.rehydrate(persistence, sid, llm=warm.llm if warm is not None else None)
        result = engine.finish()
    except ScoreValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except AadharPersistenceError as exc:
        detail = str(exc)
        status = 422 if "speak for a little longer" in detail.lower() else 409
        raise HTTPException(status_code=status, detail=detail) from exc
    _active_engines.pop(key, None)
    log_fundamentals("session_finalized", session_id=sid, status="completed")
    return result
