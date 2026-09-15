"""Owner-scoped durable API for Tark project-defense sessions."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.engines.project_defense import (
    CLIENT_TURN_ID_PATTERN,
    ProjectDefenseEngine,
    ProjectDefenseStateError,
    list_panel_types,
)
from app.engines.strict_scorer import ScoreValidationError
from app.tark_persistence import (
    GRILL_OPERATION_KIND,
    GRILL_START_OPERATION_ID,
    GRILL_START_OPERATION_KIND,
    PRESENTATION_OPERATION_KIND,
    SQLTarkPersistence,
    TarkPersistence,
    TarkPersistenceError,
    bound_request_hash,
    get_tark_persistence,
    turn_operation_id,
)

router = APIRouter(prefix="/api/project-defense", tags=["project_defense"])

# Development-only warm cache for injected test/local LLM clients. DynamoDB
# requests never read or write it; durable owner-scoped state is authoritative.
_active_engines: dict[str | int, ProjectDefenseEngine] = {}

_SUPPORTED_AUDIO = {
    "webm": {"audio/webm", "video/webm"},
    "wav": {"audio/wav", "audio/x-wav", "audio/wave"},
    "mp3": {"audio/mpeg", "audio/mp3"},
    "m4a": {"audio/mp4", "audio/x-m4a"},
    "ogg": {"audio/ogg", "application/ogg"},
}


@router.get("/panels")
def panels():
    return {"panels": list_panel_types()}


class ProjectInfo(BaseModel):
    title: str = Field(default="", max_length=200)
    problem: str = Field(default="", max_length=3000)
    solution: str = Field(default="", max_length=3000)
    tech: str = Field(default="", max_length=3000)
    role: str = Field(default="", max_length=2000)
    results: str = Field(default="", max_length=2000)
    notes: str = Field(default="", max_length=3000)


class StartRequest(BaseModel):
    project: ProjectInfo
    panel_type: str = "technical"
    intensity: int = Field(default=3, ge=1, le=5)


def _remember_engine(persistence: TarkPersistence, engine: ProjectDefenseEngine) -> None:
    if isinstance(persistence, SQLTarkPersistence) and engine.session_id is not None:
        _active_engines[engine.session_id] = engine


@router.post("/start")
def start(
    request: StartRequest,
    persistence: TarkPersistence = Depends(get_tark_persistence),
):
    engine = ProjectDefenseEngine(persistence)
    result = engine.start(
        project_info=request.project.model_dump(),
        panel_type=request.panel_type,
        intensity=request.intensity,
    )
    _remember_engine(persistence, engine)
    return result


def _capability_token(
    x_session_capability: Optional[str], legacy_form_capability: Optional[str] = None
) -> str:
    """Prefer the dedicated header while old multipart clients are phased out."""
    return (x_session_capability or "").strip() or (legacy_form_capability or "").strip()


def _valid_session_id(session_id: str) -> str:
    sid = str(session_id or "").strip()
    if not CLIENT_TURN_ID_PATTERN.fullmatch(sid):
        raise HTTPException(status_code=404, detail="Tark session not found.")
    return sid


def _authorize(persistence: TarkPersistence, session_id: str, token: str) -> None:
    # Exact owner lookup precedes capability verification: another owner always
    # gets 404, even if they possess the owner's valid session capability.
    try:
        persistence.load(session_id)
    except TarkPersistenceError as exc:
        raise HTTPException(status_code=404, detail="Tark session not found.") from exc
    if not persistence.verify_capability(session_id, token):
        raise HTTPException(status_code=403, detail="A valid Tark access token is required.")


def _load_engine(persistence: TarkPersistence, session_id: str) -> ProjectDefenseEngine:
    cached = _active_engines.get(session_id) if isinstance(persistence, SQLTarkPersistence) else None
    if cached is None and isinstance(persistence, SQLTarkPersistence) and session_id.isdigit():
        cached = _active_engines.get(int(session_id))
    try:
        engine = ProjectDefenseEngine.rehydrate_with_persistence(
            persistence, session_id, llm=cached.llm if cached is not None else None
        )
    except ProjectDefenseStateError as exc:
        status = 404 if "not found" in str(exc).lower() else 409
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    _remember_engine(persistence, engine)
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


async def _audio_bytes(audio: UploadFile) -> tuple[bytes, str, str]:
    filename, src_ext = _validated_audio_type(audio)
    payload = await audio.read(settings.tark_max_audio_bytes + 1)
    if len(payload) > settings.tark_max_audio_bytes:
        raise HTTPException(status_code=413, detail="Tark audio upload exceeds the configured size limit.")
    if not payload:
        raise HTTPException(status_code=400, detail="Empty audio file.")
    return payload, filename, src_ext


async def _transcribe_meaningful(audio_bytes: bytes, filename: str) -> str:
    from app.audio_transcribe import is_meaningful_utterance, transcribe_audio

    transcript = await transcribe_audio(audio_bytes, filename)
    return transcript if is_meaningful_utterance(transcript) else ""


async def _speech_turn(
    *,
    operation_kind: str,
    audio: UploadFile,
    session_id: str,
    client_turn_id: str,
    session_capability: Optional[str],
    persistence: TarkPersistence,
):
    sid = _valid_session_id(session_id)
    _authorize(persistence, sid, _capability_token(session_capability))
    turn_id = (client_turn_id or "").strip()
    if not CLIENT_TURN_ID_PATTERN.fullmatch(turn_id):
        raise HTTPException(status_code=422, detail="client_turn_id must be 1-128 URL-safe identifier characters.")
    audio_bytes, filename, src_ext = await _audio_bytes(audio)
    payload_hash = hashlib.sha256(audio_bytes).hexdigest()
    request_hash = bound_request_hash(operation_kind, payload_hash)
    operation_id = turn_operation_id(operation_kind, turn_id)
    try:
        claim = await run_in_threadpool(
            persistence.claim_operation,
            sid,
            operation_id,
            operation_kind,
            request_hash,
        )
    except TarkPersistenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if claim.is_replay:
        replay = dict(claim.replay_response or {})
        replay["replayed"] = True
        replay["audio_base64"] = ""
        return replay

    token = str(claim.claim_token)
    try:
        with persistence.heartbeat(sid, operation_id, operation_kind, token):
            user_text = await _transcribe_meaningful(audio_bytes, filename)
            if not user_text:
                persistence.release_operation(sid, claim)
                return {"user_text": "", "response_text": "", "audio_base64": "", "recorded": False}
            engine = _load_engine(persistence, sid)
            transcript_start = len(engine.snapshot()["transcript"])
            if operation_kind == PRESENTATION_OPERATION_KIND:
                result = engine.add_presentation(
                    user_text, audio_bytes=audio_bytes, src_ext=src_ext, persist=False
                )
                response = {
                    **result,
                    "user_text": user_text,
                    "response_text": "",
                    "audio_base64": "",
                    "replayed": False,
                }
            else:
                result = engine.answer(
                    user_text, audio_bytes=audio_bytes, src_ext=src_ext, persist=False
                )
                response = {**result, "user_text": user_text, "audio_base64": "", "replayed": False}
            snapshot = engine.snapshot()
            persistence.complete_operation(
                sid,
                claim,
                snapshot,
                snapshot["transcript"][transcript_start:],
                response,
            )
        return response
    except ProjectDefenseStateError as exc:
        persistence.release_operation(sid, claim)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except TarkPersistenceError as exc:
        persistence.release_operation(sid, claim)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HTTPException:
        persistence.release_operation(sid, claim)
        raise
    except Exception as exc:
        persistence.release_operation(sid, claim)
        raise HTTPException(status_code=500, detail="Tark speech processing failed safely.") from exc


@router.post("/message")
async def presentation_message(
    audio: UploadFile = File(...),
    session_id: str = Form(...),
    client_turn_id: str = Form(...),
    access_token: Optional[str] = Form(default=None),
    x_session_capability: Optional[str] = Header(default=None),
    persistence: TarkPersistence = Depends(get_tark_persistence),
):
    return await _speech_turn(
        operation_kind=PRESENTATION_OPERATION_KIND,
        audio=audio,
        session_id=session_id,
        client_turn_id=client_turn_id,
        session_capability=_capability_token(x_session_capability, access_token),
        persistence=persistence,
    )


@router.post("/{session_id}/grill/start")
def grill_start(
    session_id: str,
    x_session_capability: Optional[str] = Header(default=None),
    persistence: TarkPersistence = Depends(get_tark_persistence),
):
    sid = _valid_session_id(session_id)
    _authorize(persistence, sid, _capability_token(x_session_capability))
    request_hash = bound_request_hash(GRILL_START_OPERATION_KIND, sid)
    try:
        claim = persistence.claim_operation(
            sid, GRILL_START_OPERATION_ID, GRILL_START_OPERATION_KIND, request_hash
        )
        if claim.is_replay:
            return dict(claim.replay_response or {})
        engine = _load_engine(persistence, sid)
        transcript_start = len(engine.snapshot()["transcript"])
        result = engine.begin_grill(persist=False)
        snapshot = engine.snapshot()
        persistence.complete_operation(
            sid, claim, snapshot, snapshot["transcript"][transcript_start:], result
        )
        return result
    except (ProjectDefenseStateError, TarkPersistenceError) as exc:
        if "claim" in locals() and not claim.is_replay:
            persistence.release_operation(sid, claim)
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{session_id}/grill/answer")
async def grill_answer(
    session_id: str,
    audio: UploadFile = File(...),
    client_turn_id: str = Form(...),
    access_token: Optional[str] = Form(default=None),
    x_session_capability: Optional[str] = Header(default=None),
    persistence: TarkPersistence = Depends(get_tark_persistence),
):
    return await _speech_turn(
        operation_kind=GRILL_OPERATION_KIND,
        audio=audio,
        session_id=session_id,
        client_turn_id=client_turn_id,
        session_capability=_capability_token(x_session_capability, access_token),
        persistence=persistence,
    )


@router.get("/{session_id}/state")
def tark_state(
    session_id: str,
    x_session_capability: Optional[str] = Header(default=None),
    persistence: TarkPersistence = Depends(get_tark_persistence),
):
    sid = _valid_session_id(session_id)
    _authorize(persistence, sid, _capability_token(x_session_capability))
    return _load_engine(persistence, sid).get_public_state()


@router.post("/{session_id}/finish")
def finish(
    session_id: str,
    x_session_capability: Optional[str] = Header(default=None),
    persistence: TarkPersistence = Depends(get_tark_persistence),
):
    sid = _valid_session_id(session_id)
    _authorize(persistence, sid, _capability_token(x_session_capability))
    engine = _load_engine(persistence, sid)
    try:
        result = engine.finish()
    except (ProjectDefenseStateError, TarkPersistenceError) as exc:
        detail = str(exc)
        status = 422 if "speak for a little longer" in detail.lower() else 409
        raise HTTPException(status_code=status, detail=detail) from exc
    except ScoreValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _active_engines.pop(sid, None)
    return result


@router.post("/{session_id}/abandon")
def abandon(
    session_id: str,
    x_session_capability: Optional[str] = Header(default=None),
    persistence: TarkPersistence = Depends(get_tark_persistence),
):
    sid = _valid_session_id(session_id)
    _authorize(persistence, sid, _capability_token(x_session_capability))
    engine = _load_engine(persistence, sid)
    try:
        result = engine.abandon()
    except ProjectDefenseStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _active_engines.pop(sid, None)
    return result
