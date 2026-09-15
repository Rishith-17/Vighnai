"""Owner-scoped Presentation Mode routes.

Flow:
- POST /api/presentation/upload           → parse a deck into the caller's own artifact
- POST /api/presentation/start            → begin a session (full deck or slides)
- POST /api/presentation/message          → one spoken delivery chunk, replay-safe
- POST /api/presentation/{id}/qa/start    → generate Q&A questions
- POST /api/presentation/{id}/qa/answer   → answer the current Q&A question
- POST /api/presentation/{id}/finish      → strict 0-100 scoring report
- POST /api/presentation/{id}/abandon     → close without a report

Uploaded decks and sessions live in the caller's own partition, so one user can
never present against, read, or score another user's document.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from app.config import settings
from app.dialogue_persistence import (
    DialoguePersistence,
    DialoguePersistenceError,
    dialogue_persistence_factory,
)
from app.document_parser import DocumentParseError, parse_presentation
from app.engines.presentation import PresentationEngine
from app.engines.slide_content import SlideContentGenerator
from app.engines.strict_scorer import ScoreValidationError
from app.owner_persistence import OwnerPersistence, get_owner_persistence

router = APIRouter(prefix="/api/presentation", tags=["presentation"])

MODE = "presentation"
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_SLIDES = 60
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SUPPORTED_AUDIO = {
    "webm": {"audio/webm", "video/webm"},
    "wav": {"audio/wav", "audio/x-wav", "audio/wave"},
    "mp3": {"audio/mpeg", "audio/mp3"},
    "m4a": {"audio/mp4", "audio/x-m4a"},
    "ogg": {"audio/ogg", "application/ogg"},
}


def _valid_session_id(value: str) -> str:
    candidate = str(value or "").strip()
    if not _SAFE_ID.fullmatch(candidate):
        raise HTTPException(status_code=404, detail="Presentation session not found.")
    return candidate


def _bounded_slides(slides: list[dict]) -> list[dict]:
    """Bound stored deck content so one artifact always fits its item ceiling."""
    bounded: list[dict] = []
    for slide in slides[:MAX_SLIDES]:
        bullets = [str(item or "")[:300] for item in list(slide.get("bullets") or [])[:20]]
        bounded.append({
            "index": int(slide.get("index") or len(bounded) + 1),
            "title": str(slide.get("title") or "")[:200],
            "bullets": bullets,
            "notes": str(slide.get("notes") or "")[:4000],
            "text": str(slide.get("text") or "")[:4000],
        })
    return bounded


def _store_deck(owner: OwnerPersistence, filename: str, slides: list[dict], slide_count: int):
    parsed_content = {
        "filename": filename[:300],
        "slide_count": slide_count,
        "slides": _bounded_slides(slides),
    }
    try:
        return owner.save_artifact(
            doc_type=MODE, filename=filename[:300], parsed_content=parsed_content
        ), parsed_content
    except ValueError as exc:
        # Oversized decks are rejected rather than silently truncated.
        raise HTTPException(
            status_code=413,
            detail="This deck is too large to store. Split it into smaller decks and retry.",
        ) from exc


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


def _load_owned(persistence: DialoguePersistence, session_id: str) -> PresentationEngine:
    try:
        return PresentationEngine.rehydrate(persistence, session_id)
    except DialoguePersistenceError as exc:
        raise HTTPException(status_code=404, detail="Presentation session not found.") from exc


@router.post("/upload")
async def upload_presentation(
    file: UploadFile = File(...),
    owner: OwnerPersistence = Depends(get_owner_persistence),
):
    """Parse an uploaded deck and store it as the caller's own artifact."""
    file_bytes = await file.read(MAX_UPLOAD_BYTES + 1)
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Empty file.")
    if len(file_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File too large (max 25 MB).")

    filename = file.filename or "presentation.pptx"
    try:
        parsed = parse_presentation(file_bytes, filename)
    except DocumentParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    artifact_id, parsed_content = _store_deck(
        owner, filename, [slide.to_dict() for slide in parsed.slides], parsed.slide_count
    )
    return {
        "artifact_id": artifact_id,
        "filename": filename,
        "slide_count": parsed.slide_count,
        "slides": parsed_content["slides"],
    }


class StartPresentationRequest(BaseModel):
    artifact_id: int | str
    mode: str = Field(default="full", max_length=20)
    slide_indices: Optional[list[int]] = Field(default=None, max_length=MAX_SLIDES)


@router.post("/start")
def start_presentation(
    request: StartPresentationRequest,
    factory=Depends(dialogue_persistence_factory),
    owner: OwnerPersistence = Depends(get_owner_persistence),
):
    """Start a rehearsal against one of the caller's own decks."""
    artifact = owner.get_artifact(request.artifact_id, MODE)
    if artifact is None:
        raise HTTPException(status_code=404, detail="No presentation document found for the given id.")
    engine = PresentationEngine(factory(MODE))
    try:
        return engine.start_from_document(
            artifact_id=request.artifact_id,
            mode=request.mode,
            slide_indices=request.slide_indices,
            artifact=artifact,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/message")
async def presentation_message(
    audio: UploadFile = File(...),
    session_id: str = Form(...),
    client_turn_id: str = Form(...),
    factory=Depends(dialogue_persistence_factory),
):
    """Record one chunk of spoken delivery exactly once per client turn ID."""
    sid = _valid_session_id(session_id)
    turn_id = (client_turn_id or "").strip()
    if not _SAFE_ID.fullmatch(turn_id):
        raise HTTPException(
            status_code=422,
            detail="client_turn_id must be 1-128 URL-safe identifier characters.",
        )
    audio_bytes, filename, src_ext = await _bounded_audio(audio)
    persistence = factory(MODE)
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
                return {"user_text": "", "response_text": "", "audio_base64": "", "recorded": False}

            start = len(engine._transcript)
            result = engine.add_delivery(user_text, audio_bytes=audio_bytes, src_ext=src_ext)
            response = {
                **result,
                "user_text": user_text,
                # Delivery is judged silently; the panel never interrupts.
                "response_text": "",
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
            status_code=503, detail="Delivery processing is temporarily unavailable. Please retry."
        ) from exc


def _commit_phase_operation(
    persistence: DialoguePersistence,
    engine: PresentationEngine,
    session_id: str,
    operation_id: str,
    mutate,
):
    """Run one non-audio phase transition exactly once."""
    try:
        claim = persistence.claim_turn(session_id, operation_id, operation_id)
    except DialoguePersistenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if claim.is_replay:
        return dict(claim.replay_response or {})
    try:
        start = len(engine._transcript)
        result = mutate(engine)
        persistence.complete_turn(
            session_id, claim, engine.snapshot(), engine._transcript[start:], result
        )
        return result
    except DialoguePersistenceError as exc:
        persistence.release_turn(session_id, claim)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception:
        persistence.release_turn(session_id, claim)
        raise


@router.post("/{session_id}/qa/start")
def start_qa(session_id: str, factory=Depends(dialogue_persistence_factory)):
    """Generate audience questions once and return the first one."""
    sid = _valid_session_id(session_id)
    persistence = factory(MODE)
    engine = _load_owned(persistence, sid)
    return _commit_phase_operation(
        persistence, engine, sid, "presentation:qa:start", lambda current: current.begin_qa()
    )


@router.post("/{session_id}/qa/answer")
async def answer_qa(
    session_id: str,
    audio: UploadFile = File(...),
    client_turn_id: str = Form(...),
    factory=Depends(dialogue_persistence_factory),
):
    """Record the presenter's answer to the current audience question."""
    sid = _valid_session_id(session_id)
    turn_id = (client_turn_id or "").strip()
    if not _SAFE_ID.fullmatch(turn_id):
        raise HTTPException(
            status_code=422,
            detail="client_turn_id must be 1-128 URL-safe identifier characters.",
        )
    audio_bytes, filename, _src_ext = await _bounded_audio(audio)
    persistence = factory(MODE)
    engine = _load_owned(persistence, sid)

    try:
        claim = persistence.claim_turn(sid, turn_id, hashlib.sha256(audio_bytes).hexdigest())
    except DialoguePersistenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if claim.is_replay:
        return {**dict(claim.replay_response or {}), "replayed": True}

    try:
        with persistence.heartbeat(sid, claim):
            from app.audio_transcribe import is_meaningful_utterance, transcribe_audio

            user_text = await transcribe_audio(audio_bytes, filename)
            if not is_meaningful_utterance(user_text):
                persistence.release_turn(sid, claim)
                return {"user_text": "", "phase": "qa", "qa_complete": False}

            start = len(engine._transcript)
            result = engine.answer_qa(user_text)
            response = {**result, "user_text": user_text, "replayed": False}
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
            status_code=503, detail="Answer processing is temporarily unavailable. Please retry."
        ) from exc


@router.post("/{session_id}/finish")
def finish_presentation(session_id: str, factory=Depends(dialogue_persistence_factory)):
    """Score a rehearsal only when the scorer has sufficient valid evidence."""
    sid = _valid_session_id(session_id)
    persistence = factory(MODE)
    engine = _load_owned(persistence, sid)
    try:
        return engine.finish()
    except ScoreValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DialoguePersistenceError as exc:
        detail = str(exc)
        lowered = detail.lower()
        if "meaningful participant" in lowered or "speak for a little longer" in lowered:
            raise HTTPException(status_code=422, detail=detail) from exc
        raise HTTPException(status_code=409, detail=detail) from exc
    except Exception as exc:
        from app.repositories import SessionEvidenceError

        if isinstance(exc, SessionEvidenceError):
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        raise


@router.post("/{session_id}/abandon")
def abandon_presentation(session_id: str, factory=Depends(dialogue_persistence_factory)):
    """Close an unfinished rehearsal without a report or progress credit."""
    sid = _valid_session_id(session_id)
    persistence = factory(MODE)
    engine = _load_owned(persistence, sid)
    try:
        return engine.abandon()
    except DialoguePersistenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


# ── Slide content generation (content only, no .pptx) ──


class GenerateDeckRequest(BaseModel):
    topic: str = Field(max_length=300)
    num_slides: int = Field(default=6, ge=1, le=20)
    enrich: bool = False


@router.post("/generate-deck")
def generate_deck(
    request: GenerateDeckRequest,
    owner: OwnerPersistence = Depends(get_owner_persistence),
):
    """Generate deck content from a topic and store it as the caller's artifact."""
    try:
        deck = SlideContentGenerator().generate_deck(
            topic=request.topic, num_slides=request.num_slides, enrich=request.enrich
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    slides = [
        {
            "index": slide["index"],
            "title": slide["title"],
            "bullets": slide["bullets"],
            "notes": slide.get("script", ""),
            "text": " ".join(slide["bullets"])
            + ((" " + slide.get("script", "")) if slide.get("script") else ""),
        }
        for slide in deck["slides"]
    ]
    artifact_id, _parsed = _store_deck(
        owner, f"{deck['title']}.generated", slides, deck["slide_count"]
    )
    deck["artifact_id"] = artifact_id
    return deck


class GenerateSlideScriptRequest(BaseModel):
    title: str = Field(max_length=300)
    bullets: list[str] = Field(default_factory=list, max_length=20)
    text: str = Field(default="", max_length=4000)
    enrich: bool = False


@router.post("/generate-slide-script")
def generate_slide_script(request: GenerateSlideScriptRequest):
    """Generate a spoken script for a single slide from its actual content."""
    return SlideContentGenerator().generate_slide_script(
        title=request.title,
        bullets=request.bullets,
        text=request.text,
        enrich=request.enrich,
    )
