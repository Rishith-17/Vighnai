"""Owner-scoped conversation and confidence practice routes.

Every operation resolves the caller's own session from verified identity, so a
session ID belonging to another owner is indistinguishable from one that does
not exist. Spoken turns are replay-safe and serialized per session.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from app.config import settings
from app.dialogue_persistence import (
    DialoguePersistence,
    DialoguePersistenceError,
    dialogue_persistence_factory,
)
from app.engines.conversation import ConversationEngine

router = APIRouter(prefix="/api/conversation", tags=["conversation"])

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SUPPORTED_AUDIO = {
    "webm": {"audio/webm", "video/webm"},
    "wav": {"audio/wav", "audio/x-wav", "audio/wave"},
    "mp3": {"audio/mpeg", "audio/mp3"},
    "m4a": {"audio/mp4", "audio/x-m4a"},
    "ogg": {"audio/ogg", "application/ogg"},
}
DialogueMode = Literal["conversation", "confidence"]


class StartConversationRequest(BaseModel):
    mode: DialogueMode = "conversation"
    topic: str = Field(default="", max_length=200)
    difficulty: int = Field(default=3, ge=1, le=5)


def _valid_session_id(value: str) -> str:
    candidate = str(value or "").strip()
    if not _SAFE_ID.fullmatch(candidate):
        raise HTTPException(status_code=404, detail="Conversation session not found.")
    return candidate


def _persistence(factory, mode: str) -> DialoguePersistence:
    return factory(mode)


def _resolve_owned(factory, session_id: str) -> tuple[DialoguePersistence, ConversationEngine]:
    """Load the caller's own session, trying only the two dialogue practice modes."""
    sid = _valid_session_id(session_id)
    for mode in ("conversation", "confidence"):
        persistence = _persistence(factory, mode)
        try:
            engine = ConversationEngine.rehydrate(persistence, sid)
        except DialoguePersistenceError:
            continue
        return persistence, engine
    raise HTTPException(status_code=404, detail="Conversation session not found.")


def _is_evidence_failure(detail: str) -> bool:
    """Distinguish a correctable evidence shortfall from a lifecycle conflict."""
    lowered = detail.lower()
    return any(
        marker in lowered
        for marker in ("meaningful participant", "speak for a little longer", "exchanges")
    )


def _validated_audio(audio: UploadFile) -> tuple[str, str]:
    filename = audio.filename or ""
    extension = Path(filename).suffix.lower().lstrip(".")
    content_type = (audio.content_type or "").split(";", 1)[0].strip().lower()
    if extension not in _SUPPORTED_AUDIO:
        raise HTTPException(status_code=400, detail="Unsupported audio file extension.")
    if content_type not in _SUPPORTED_AUDIO[extension]:
        raise HTTPException(status_code=400, detail="Unsupported or mismatched audio content type.")
    return filename, extension


@router.post("/start")
def start_conversation(
    request: StartConversationRequest,
    factory=Depends(dialogue_persistence_factory),
):
    """Create the caller's authoritative session for messages and completion."""
    engine = ConversationEngine(_persistence(factory, request.mode))
    return engine.start_session(
        topic=request.topic, difficulty=request.difficulty, mode=request.mode
    )


@router.post("/message")
async def handle_message(
    audio: UploadFile = File(...),
    session_id: str = Form(...),
    client_turn_id: str = Form(...),
    mode: DialogueMode = Form(default="conversation"),
    factory=Depends(dialogue_persistence_factory),
):
    """Transcribe one spoken turn and reply, exactly once per client turn ID."""
    sid = _valid_session_id(session_id)
    turn_id = (client_turn_id or "").strip()
    if not _SAFE_ID.fullmatch(turn_id):
        raise HTTPException(
            status_code=422,
            detail="client_turn_id must be 1-128 URL-safe identifier characters.",
        )
    filename, _extension = _validated_audio(audio)
    limit = settings.interview_max_audio_bytes
    audio_bytes = await audio.read(limit + 1)
    if len(audio_bytes) > limit:
        raise HTTPException(status_code=413, detail="Audio upload exceeds the configured size limit.")
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file.")

    persistence = _persistence(factory, mode)
    try:
        engine = ConversationEngine.rehydrate(persistence, sid)
    except DialoguePersistenceError as exc:
        raise HTTPException(status_code=404, detail="Conversation session not found.") from exc

    request_hash = hashlib.sha256(audio_bytes).hexdigest()
    try:
        claim = persistence.claim_turn(sid, turn_id, request_hash)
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
                # Silence or noise: release the claim so the same ID can retry.
                persistence.release_turn(sid, claim)
                return {"user_text": "", "response_text": "", "audio_base64": "", "recorded": False}

            start = len(engine.get_transcript())
            result = engine.send_message(user_text)
            response = {
                "user_text": user_text,
                "response_text": result["response_text"],
                "turn_count": result["turn_count"],
                # Speech synthesis happens in the browser, so no audio is returned.
                "audio_base64": "",
                "recorded": True,
                "replayed": False,
            }
            persistence.complete_turn(
                sid, claim, engine.snapshot(), engine.get_transcript()[start:], response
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
            status_code=503, detail="Conversation processing is temporarily unavailable. Please retry."
        ) from exc


@router.post("/{session_id}/end")
def end_conversation(session_id: str, factory=Depends(dialogue_persistence_factory)):
    """Complete only a real participant conversation; never fabricate evidence."""
    _persistence_unused, engine = _resolve_owned(factory, session_id)
    try:
        return engine.end_session()
    except DialoguePersistenceError as exc:
        detail = str(exc)
        if _is_evidence_failure(detail):
            # An attempt without real participant speech is closed out rather
            # than left active, so it can never be reported or counted later.
            engine.abandon()
            raise HTTPException(status_code=422, detail=detail) from exc
        raise HTTPException(status_code=409, detail=detail) from exc


@router.post("/{session_id}/abandon")
def abandon_conversation(session_id: str, factory=Depends(dialogue_persistence_factory)):
    """Abandon an unfinished conversation without a report or progress credit."""
    _persistence_unused, engine = _resolve_owned(factory, session_id)
    try:
        return engine.abandon()
    except DialoguePersistenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
