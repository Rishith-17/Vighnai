"""Owner-scoped Social Confidence routes.

Roleplay (voice):
- GET  /api/social/scenarios              → scenario catalog
- POST /api/social/roleplay/start         → begin a roleplay
- POST /api/social/roleplay/message       → one spoken line, replay-safe
- POST /api/social/roleplay/{id}/end      → charisma report
- POST /api/social/roleplay/{id}/abandon  → close without a report

Advice (no voice):
- POST /api/social/advice                 → structured coaching for a situation

Live roleplay state is durable and owner-scoped, so a session survives restarts
and is unreachable by any other authenticated caller.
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
from app.engines.social import SocialEngine, list_social_scenarios
from app.engines.strict_scorer import ScoreValidationError

router = APIRouter(prefix="/api/social", tags=["social"])

_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SUPPORTED_AUDIO = {
    "webm": {"audio/webm", "video/webm"},
    "wav": {"audio/wav", "audio/x-wav", "audio/wave"},
    "mp3": {"audio/mpeg", "audio/mp3"},
    "m4a": {"audio/mp4", "audio/x-m4a"},
    "ogg": {"audio/ogg", "application/ogg"},
}


@router.get("/scenarios")
def scenarios():
    return {"scenarios": list_social_scenarios()}


class StartRoleplayRequest(BaseModel):
    scenario: str = Field(default="cafe", max_length=60)
    difficulty: int = Field(default=3, ge=1, le=5)


class AdviceRequest(BaseModel):
    situation: str = Field(max_length=4000)


def _valid_session_id(value: str) -> str:
    candidate = str(value or "").strip()
    if not _SAFE_ID.fullmatch(candidate):
        raise HTTPException(status_code=404, detail="Social session not found.")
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


def _load_owned(persistence: DialoguePersistence, session_id: str) -> SocialEngine:
    try:
        return SocialEngine.rehydrate(persistence, session_id)
    except DialoguePersistenceError as exc:
        raise HTTPException(status_code=404, detail="Social session not found.") from exc


@router.post("/roleplay/start")
def start_roleplay(
    request: StartRoleplayRequest,
    factory=Depends(dialogue_persistence_factory),
):
    engine = SocialEngine(factory("social"))
    return engine.start_roleplay(scenario=request.scenario, difficulty=request.difficulty)


@router.post("/roleplay/message")
async def roleplay_message(
    audio: UploadFile = File(...),
    session_id: str = Form(...),
    client_turn_id: str = Form(...),
    factory=Depends(dialogue_persistence_factory),
):
    """Process one spoken line exactly once per client turn ID."""
    sid = _valid_session_id(session_id)
    turn_id = (client_turn_id or "").strip()
    if not _SAFE_ID.fullmatch(turn_id):
        raise HTTPException(
            status_code=422,
            detail="client_turn_id must be 1-128 URL-safe identifier characters.",
        )
    audio_bytes, filename, src_ext = await _bounded_audio(audio)
    persistence = factory("social")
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
                return {"user_text": "", "response_text": "", "audio_base64": ""}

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
            status_code=503, detail="Social processing is temporarily unavailable. Please retry."
        ) from exc


@router.post("/roleplay/{session_id}/end")
def end_roleplay(session_id: str, factory=Depends(dialogue_persistence_factory)):
    persistence = factory("social")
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


@router.post("/roleplay/{session_id}/abandon")
def abandon_roleplay(session_id: str, factory=Depends(dialogue_persistence_factory)):
    persistence = factory("social")
    engine = _load_owned(persistence, _valid_session_id(session_id))
    try:
        return engine.abandon()
    except DialoguePersistenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/roleplay/{session_id}/moment/retry")
async def retry_moment(
    session_id: str,
    audio: UploadFile = File(...),
    persona_line: str = Form(default="", max_length=2000),
    original_line: str = Form(default="", max_length=2000),
    factory=Depends(dialogue_persistence_factory),
):
    """Re-practise one moment. This is pure evaluation and saves nothing durable."""
    persistence = factory("social")
    engine = _load_owned(persistence, _valid_session_id(session_id))
    audio_bytes, filename, _src_ext = await _bounded_audio(audio)

    from app.audio_transcribe import is_meaningful_utterance, transcribe_audio

    new_line = await transcribe_audio(audio_bytes, filename)
    if not is_meaningful_utterance(new_line):
        return {"user_text": "", "better": False, "improvement_note": "", "skill": ""}
    result = engine.retry_moment(
        persona_line=persona_line, original_line=original_line, new_line=new_line
    )
    result["user_text"] = new_line
    return result


@router.get("/progress")
def progress(factory=Depends(dialogue_persistence_factory)):
    """Return this owner's own social score history on the 0-10 scale."""
    from app.dialogue_persistence import SQLDialoguePersistence

    persistence = factory("social")
    if isinstance(persistence, SQLDialoguePersistence):
        from app.repositories import SkillScoreRepository

        return {
            "history": SkillScoreRepository.get_history_by_category(
                persistence.db, category="communication", session_type="social"
            )
        }

    from app.owner_persistence import DynamoDBOwnerPersistence

    surface = DynamoDBOwnerPersistence(persistence.repository, persistence.user)
    history: dict[str, list[dict[str, object]]] = {}
    for report in reversed(surface.recent_reports(limit=30, mode="social")):
        for skill, value in dict(report.get("category_scores") or {}).items():
            if isinstance(value, (int, float)):
                history.setdefault(skill, []).append(
                    {"score": round(float(value) / 10.0, 1), "at": report.get("created_at")}
                )
    return {"history": history}


@router.post("/advice")
def advice(request: AdviceRequest, factory=Depends(dialogue_persistence_factory)):
    if not (request.situation or "").strip():
        raise HTTPException(status_code=400, detail="Please describe your situation.")
    # Advice is stateless coaching: it reads and writes no session data.
    return SocialEngine(factory("social")).advise(request.situation)
