"""Owner-scoped Group Discussion (GD) routes.

- GET  /api/group-discussion/topics                 → topic catalog
- POST /api/group-discussion/start                  → begin a GD (seeds panel opening)
- POST /api/group-discussion/message                → one spoken contribution, replay-safe
- POST /api/group-discussion/{id}/end               → placement-style GD report
- POST /api/group-discussion/{id}/abandon           → close without a report

Live GD state is durable and owner-scoped, so a session survives restarts and is
unreachable by any other authenticated caller.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from app.config import settings
from app.dialogue_persistence import (
    DialoguePersistence,
    DialoguePersistenceError,
    dialogue_persistence_factory,
)
from app.engines.group_discussion import GroupDiscussionEngine, list_gd_topics
from app.engines.strict_scorer import ScoreValidationError

router = APIRouter(prefix="/api/group-discussion", tags=["group-discussion"])

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SUPPORTED_AUDIO = {
    "webm": {"audio/webm", "video/webm"},
    "wav": {"audio/wav", "audio/x-wav", "audio/wave"},
    "mp3": {"audio/mpeg", "audio/mp3"},
    "m4a": {"audio/mp4", "audio/x-m4a"},
    "ogg": {"audio/ogg", "application/ogg"},
}


class StartGDRequest(BaseModel):
    topic: str = Field(default="wfh", max_length=60)
    difficulty: int = Field(default=3, ge=1, le=5)


@router.get("/topics")
def topics():
    return {"topics": list_gd_topics()}


def _valid_session_id(value: str) -> str:
    candidate = str(value or "").strip()
    if not _SAFE_ID.fullmatch(candidate):
        raise HTTPException(status_code=404, detail="Group discussion session not found.")
    return candidate


def _validated_audio(audio: UploadFile) -> tuple[str, str]:
    filename = audio.filename or ""
    extension = Path(filename).suffix.lower().lstrip(".")
    content_type = (audio.content_type or "").split(";", 1)[0].strip().lower()
    if extension not in _SUPPORTED_AUDIO:
        raise HTTPException(status_code=400, detail="Unsupported audio file extension.")
    if content_type not in _SUPPORTED_AUDIO[extension]:
        raise HTTPException(status_code=400, detail="Unsupported or mismatched audio content type.")
    return filename, extension


async def _bounded_audio(audio: UploadFile) -> tuple[bytes, str, str]:
    filename, extension = _validated_audio(audio)
    limit = settings.interview_max_audio_bytes
    payload = await audio.read(limit + 1)
    if len(payload) > limit:
        raise HTTPException(status_code=413, detail="Audio upload exceeds the configured size limit.")
    if not payload:
        raise HTTPException(status_code=400, detail="Empty audio file.")
    return payload, filename, extension


def _load_owned(persistence: DialoguePersistence, session_id: str) -> GroupDiscussionEngine:
    try:
        return GroupDiscussionEngine.rehydrate(persistence, session_id)
    except DialoguePersistenceError as exc:
        raise HTTPException(status_code=404, detail="Group discussion session not found.") from exc


@router.post("/start")
def start_discussion(
    request: StartGDRequest,
    factory=Depends(dialogue_persistence_factory),
):
    engine = GroupDiscussionEngine(factory("group_discussion"))
    return engine.start_discussion(topic=request.topic, difficulty=request.difficulty)


@router.post("/message")
async def discussion_message(
    audio: UploadFile = File(...),
    session_id: str = Form(...),
    client_turn_id: str = Form(...),
    factory=Depends(dialogue_persistence_factory),
):
    """Process one spoken contribution exactly once per client turn ID."""
    sid = _valid_session_id(session_id)
    turn_id = (client_turn_id or "").strip()
    if not _SAFE_ID.fullmatch(turn_id):
        raise HTTPException(
            status_code=422,
            detail="client_turn_id must be 1-128 URL-safe identifier characters.",
        )
    audio_bytes, filename, src_ext = await _bounded_audio(audio)
    persistence = factory("group_discussion")
    engine = _load_owned(persistence, sid)

    try:
        claim = persistence.claim_turn(sid, turn_id, hashlib.sha256(audio_bytes).hexdigest())
    except DialoguePersistenceError as exc:
        detail = str(exc)
        status = 404 if "not found" in detail.lower() else 409
        raise HTTPException(status_code=status, detail=detail) from exc
    if claim.is_replay:
        return {**dict(claim.replay_response or {}), "replayed": True, "audio_base64": ""}

    try:
        with persistence.heartbeat(sid, claim):
            from app.audio_transcribe import is_meaningful_utterance, transcribe_audio

            user_text = await transcribe_audio(audio_bytes, filename)
            if not is_meaningful_utterance(user_text):
                persistence.release_turn(sid, claim)
                return {"user_text": "", "panel": [], "response_text": "", "audio_base64": ""}

            start = len(engine._transcript)
            result = engine.send_message(user_text, audio_bytes=audio_bytes, src_ext=src_ext)
            response = {
                **result,
                "user_text": user_text,
                "audio_base64": "",
                "replayed": False,
            }
            persistence.complete_turn(
                sid, claim, engine.snapshot(), engine._transcript[start:], response
            )
        return response
    except DialoguePersistenceError as exc:
        persistence.release_turn(sid, claim)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HTTPException:
        persistence.release_turn(sid, claim)
        raise
    except Exception as exc:
        persistence.release_turn(sid, claim)
        raise HTTPException(
            status_code=503, detail="Group discussion processing is temporarily unavailable. Please retry."
        ) from exc


@router.post("/{session_id}/end")
def end_discussion(session_id: str, factory=Depends(dialogue_persistence_factory)):
    persistence = factory("group_discussion")
    sid = _valid_session_id(session_id)
    engine = _load_owned(persistence, sid)
    try:
        return engine.end()
    except ScoreValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DialoguePersistenceError as exc:
        detail = str(exc)
        lowered = detail.lower()
        if "meaningful participant" in lowered or "speak for a little longer" in lowered:
            raise HTTPException(status_code=422, detail=detail) from exc
        raise HTTPException(status_code=409, detail=detail) from exc


@router.post("/{session_id}/abandon")
def abandon_discussion(session_id: str, factory=Depends(dialogue_persistence_factory)):
    persistence = factory("group_discussion")
    engine = _load_owned(persistence, _valid_session_id(session_id))
    try:
        return engine.abandon()
    except DialoguePersistenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
