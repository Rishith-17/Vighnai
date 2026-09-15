"""Dedicated API for the durable Mulaqat adaptive interview."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field, model_validator

from app.config import settings
from app.engines.interview import CLIENT_TURN_ID_PATTERN, InterviewEngine, InterviewStateError
from app.engines.strict_scorer import ScoreValidationError
from app.interview_blueprint import MAX_JOB_DESCRIPTION_CHARS
from app.interview_persistence import (
    InterviewPersistence,
    InterviewPersistenceError,
    get_interview_persistence,
)

router = APIRouter(prefix="/api/interview", tags=["interview"])

# A warm cache only. Persisted state is authoritative and every missing cache
# entry is rehydrated; no endpoint creates a replacement/shadow session.
_active_engines: dict[str | int, InterviewEngine] = {}

_SUPPORTED_AUDIO = {
    "webm": {"audio/webm", "video/webm"},
    "wav": {"audio/wav", "audio/x-wav", "audio/wave"},
    "mp3": {"audio/mpeg", "audio/mp3"},
    "m4a": {"audio/mp4", "audio/x-m4a"},
    "ogg": {"audio/ogg", "application/ogg"},
}


class InterviewSetupRequest(BaseModel):
    interview_type: Literal["recruiter", "behavioral", "technical", "hiring_manager", "system_design", "full"]
    role_family: Literal["software", "data", "product", "design", "sales", "marketing", "finance", "consulting", "campus"]
    target_role: str = Field(min_length=1, max_length=200)
    seniority: Literal["entry", "mid", "senior", "lead"]
    duration: Literal[10, 20, 30, 45, 60]
    difficulty: int = Field(ge=1, le=5)
    # Opaque owner-scoped artifact identifier; ownership is verified downstream.
    resume_artifact_id: Optional[int | str] = Field(default=None)
    job_description: str = Field(default="", max_length=MAX_JOB_DESCRIPTION_CHARS)

    @model_validator(mode="after")
    def validate_full_duration(self):
        if self.interview_type == "full" and self.duration < 20:
            raise ValueError("A full interview requires at least 20 minutes.")
        return self


@router.post("/start")
def start_interview(
    request: InterviewSetupRequest,
    persistence: InterviewPersistence = Depends(get_interview_persistence),
):
    engine = InterviewEngine(persistence=persistence)
    try:
        result = engine.start(request.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _active_engines[result["session_id"]] = engine
    return result


def _capability_token(x_session_capability: Optional[str]) -> str:
    """Read only the dedicated possession-proof header, never Authorization."""
    return (x_session_capability or "").strip()


def _authorize(
    persistence: InterviewPersistence, session_id: str, token: str
) -> None:
    # The exact owner partition lookup intentionally precedes capability
    # verification so another account always receives 404, even with a valid
    # capability copied from the owner.
    try:
        persistence.load(session_id)
    except InterviewPersistenceError as exc:
        raise HTTPException(status_code=404, detail="Interview session not found.") from exc
    if not persistence.verify_capability(session_id, token):
        raise HTTPException(status_code=403, detail="A valid interview access token is required.")


def _load_engine(
    persistence: InterviewPersistence, session_id: str
) -> InterviewEngine:
    # Always refresh the durable snapshot. The cache only preserves an injected
    # LLM client; it is never treated as authoritative orchestration state.
    cached = _active_engines.get(session_id)
    if cached is None and session_id.isdigit():
        cached = _active_engines.get(int(session_id))
    try:
        engine = InterviewEngine.rehydrate_with_persistence(
            persistence, session_id, llm=cached.llm if cached is not None else None
        )
    except InterviewStateError as exc:
        status = 404 if "not found" in str(exc).lower() else 409
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    _active_engines[session_id] = engine
    return engine


def _validated_audio_type(audio: UploadFile) -> tuple[str, str]:
    filename = audio.filename or ""
    extension = Path(filename).suffix.lower().lstrip(".")
    content_type = (audio.content_type or "").split(";", 1)[0].strip().lower()
    if extension not in _SUPPORTED_AUDIO:
        raise HTTPException(status_code=400, detail="Unsupported audio file extension.")
    if content_type not in _SUPPORTED_AUDIO[extension]:
        raise HTTPException(status_code=400, detail="Unsupported or mismatched audio content type.")
    return filename, extension


@router.post("/message")
async def interview_message(
    audio: UploadFile = File(...),
    session_id: str = Form(...),
    client_turn_id: str = Form(...),
    access_token: Optional[str] = Form(default=None),
    x_session_capability: Optional[str] = Header(default=None),
    persistence: InterviewPersistence = Depends(get_interview_persistence),
):
    sid = (session_id or "").strip()
    if not CLIENT_TURN_ID_PATTERN.fullmatch(sid):
        raise HTTPException(status_code=404, detail="Interview session not found.")
    _authorize(
        persistence,
        sid,
        _capability_token(x_session_capability) or (access_token or "").strip(),
    )
    if not CLIENT_TURN_ID_PATTERN.fullmatch((client_turn_id or "").strip()):
        raise HTTPException(
            status_code=422,
            detail="client_turn_id is required and must be 1-128 URL-safe identifier characters.",
        )
    engine = _load_engine(persistence, sid)
    filename, src_ext = _validated_audio_type(audio)

    audio_bytes = await audio.read(settings.interview_max_audio_bytes + 1)
    if len(audio_bytes) > settings.interview_max_audio_bytes:
        raise HTTPException(status_code=413, detail="Audio upload exceeds the configured size limit.")
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file.")

    request_hash = hashlib.sha256(audio_bytes).hexdigest()
    try:
        replay = persistence.completed_turn_replay(
            sid, client_turn_id, request_hash
        )
    except InterviewPersistenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if replay and replay.get("user_text"):
        replay["audio_base64"] = ""
        return replay

    # Deliberately identical to resume-interview: shared Sarvam STT, then the
    # same meaningful-utterance guard before any engine mutation.
    from app.audio_transcribe import is_meaningful_utterance, transcribe_audio

    user_text = await transcribe_audio(audio_bytes, filename)
    if not is_meaningful_utterance(user_text):
        return {"user_text": "", "response_text": "", "audio_base64": ""}

    try:
        result = engine.send_message(
            user_text,
            audio_bytes=audio_bytes,
            src_ext=src_ext,
            client_turn_id=client_turn_id,
        )
    except InterviewStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    result.setdefault("user_text", user_text)
    result["audio_base64"] = ""
    return result


@router.get("/{session_id}/state")
def interview_state(
    session_id: str,
    x_session_capability: Optional[str] = Header(default=None),
    persistence: InterviewPersistence = Depends(get_interview_persistence),
):
    _authorize(persistence, session_id, _capability_token(x_session_capability))
    return _load_engine(persistence, session_id).get_public_state()


@router.post("/{session_id}/end")
def end_interview(
    session_id: str,
    x_session_capability: Optional[str] = Header(default=None),
    persistence: InterviewPersistence = Depends(get_interview_persistence),
):
    _authorize(persistence, session_id, _capability_token(x_session_capability))
    engine = _load_engine(persistence, session_id)
    try:
        result = engine.end()
    except InterviewStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (ScoreValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _active_engines.pop(session_id, None)
    return result


@router.post("/{session_id}/abandon")
def abandon_interview_route(
    session_id: str,
    x_session_capability: Optional[str] = Header(default=None),
    persistence: InterviewPersistence = Depends(get_interview_persistence),
):
    _authorize(persistence, session_id, _capability_token(x_session_capability))
    engine = _load_engine(persistence, session_id)
    try:
        result = engine.abandon()
    except InterviewStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _active_engines.pop(session_id, None)
    return result
