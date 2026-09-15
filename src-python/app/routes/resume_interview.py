"""Owner-scoped Resume Interview Mode routes.

Flow:
- POST /api/resume-interview/upload       → parse a resume into the caller's artifact
- POST /api/resume-interview/start        → begin a resume-driven interview
- POST /api/resume-interview/message      → one spoken answer, replay-safe
- POST /api/resume-interview/{id}/end     → strict 0-100 scoring report
- POST /api/resume-interview/{id}/abandon → close without a report

Uploaded resumes and sessions live in the caller's own partition, so one user
can never interview against, read, or score another user's resume.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from app.config import settings
from app.dialogue_persistence import (
    DialoguePersistence,
    DialoguePersistenceError,
    dialogue_persistence_factory,
)
from app.document_parser import (
    DocumentParseError,
    MIN_RESUME_TEXT_CHARS,
    build_parsed_resume,
    extract_resume_text_local,
    is_image_filename,
)
from app.engines.resume_interview import ResumeInterviewEngine
from app.engines.strict_scorer import ScoreValidationError
from app.owner_persistence import OwnerPersistence, get_owner_persistence
from app.resume_ocr import ocr_resume_image, ocr_resume_pdf

router = APIRouter(prefix="/api/resume-interview", tags=["resume_interview"])

MODE = "resume_interview"
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
# Parsed resume text is bounded so one artifact always fits its item ceiling.
MAX_RESUME_TEXT_CHARS = 20_000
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
        raise HTTPException(status_code=404, detail="Interview session not found.")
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


def _load_owned(persistence: DialoguePersistence, session_id: str) -> ResumeInterviewEngine:
    try:
        return ResumeInterviewEngine.rehydrate(persistence, session_id)
    except DialoguePersistenceError as exc:
        raise HTTPException(status_code=404, detail="Interview session not found.") from exc


@router.post("/upload")
async def upload_resume(
    file: UploadFile = File(...),
    owner: OwnerPersistence = Depends(get_owner_persistence),
):
    """Parse an uploaded resume and store it as the caller's own artifact.

    Supports .pdf, .docx, .txt, and images. When local extraction finds little
    text (a scanned resume), it falls back to OCR.
    """
    file_bytes = await file.read(MAX_UPLOAD_BYTES + 1)
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Empty file.")
    if len(file_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File too large (max 25 MB).")

    filename = file.filename or "resume.pdf"
    try:
        text = extract_resume_text_local(file_bytes, filename)
    except DocumentParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    used_ocr = False
    ocr_provider = "none"
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    is_image = is_image_filename(filename)
    is_pdf = extension == "pdf"

    # OCR fallback only for formats that can be image-based. Text formats are
    # inherently text, so any content is accepted.
    if len(text) < MIN_RESUME_TEXT_CHARS and (is_pdf or is_image):
        try:
            result = (
                await ocr_resume_image(file_bytes, filename=filename)
                if is_image
                else await ocr_resume_pdf(file_bytes, filename=filename)
            )
            ocr_text, provider = result.text, result.provider
        except Exception:
            ocr_text, provider = "", "none"
        if ocr_text and len(ocr_text) >= len(text):
            text, used_ocr, ocr_provider = ocr_text, True, provider

    minimum = MIN_RESUME_TEXT_CHARS if (is_pdf or is_image) else 1
    if len(text.strip()) < minimum:
        detail = (
            "Couldn't read enough text from this resume, even with OCR. "
            "Try a clearer scan, a higher-resolution image, or a text-based PDF/DOCX."
            if (is_pdf or is_image)
            else "No text found in the file."
        )
        raise HTTPException(status_code=400, detail=detail)

    parsed = build_parsed_resume(text[:MAX_RESUME_TEXT_CHARS], filename)
    parsed_content = parsed.to_dict()
    parsed_content["full_text"] = str(parsed_content.get("full_text") or "")[:MAX_RESUME_TEXT_CHARS]
    try:
        artifact_id = owner.save_artifact(
            doc_type=MODE, filename=filename[:300], parsed_content=parsed_content
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=413,
            detail="This resume is too large to store. Try a shorter or text-based version.",
        ) from exc

    return {
        "artifact_id": artifact_id,
        "filename": filename,
        "sections": list(parsed.sections.keys()),
        "char_count": len(parsed_content["full_text"]),
        "used_ocr": used_ocr,
        "ocr_provider": ocr_provider,
    }


class StartInterviewRequest(BaseModel):
    artifact_id: int | str


@router.post("/start")
def start_interview(
    request: StartInterviewRequest,
    factory=Depends(dialogue_persistence_factory),
    owner: OwnerPersistence = Depends(get_owner_persistence),
):
    """Start an interview against one of the caller's own resumes."""
    artifact = owner.get_artifact(request.artifact_id, MODE)
    if artifact is None:
        raise HTTPException(status_code=404, detail="No resume document found for the given id.")
    engine = ResumeInterviewEngine(factory(MODE))
    try:
        return engine.start_from_resume(request.artifact_id, artifact=artifact)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/message")
async def interview_message(
    audio: UploadFile = File(...),
    session_id: str = Form(...),
    client_turn_id: str = Form(...),
    factory=Depends(dialogue_persistence_factory),
):
    """Process one spoken answer exactly once per client turn ID."""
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
                return {"user_text": "", "response_text": "", "audio_base64": ""}

            start = len(engine._transcript)
            result = engine.send_message(user_text, audio_bytes=audio_bytes, src_ext=src_ext)
            response = {
                **result,
                "user_text": user_text,
                # Speech synthesis happens in the browser.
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
            status_code=503, detail="Answer processing is temporarily unavailable. Please retry."
        ) from exc


@router.post("/{session_id}/end")
def end_interview(session_id: str, factory=Depends(dialogue_persistence_factory)):
    """Finalize only a valid, evidence-backed interview assessment."""
    from app.repositories import SessionEvidenceError

    sid = _valid_session_id(session_id)
    persistence = factory(MODE)
    engine = _load_owned(persistence, sid)
    try:
        return engine.end()
    except (ScoreValidationError, SessionEvidenceError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except DialoguePersistenceError as exc:
        detail = str(exc)
        lowered = detail.lower()
        if "meaningful participant" in lowered or "speak for a little longer" in lowered:
            raise HTTPException(status_code=422, detail=detail) from exc
        raise HTTPException(status_code=409, detail=detail) from exc


@router.post("/{session_id}/abandon")
def abandon_interview(session_id: str, factory=Depends(dialogue_persistence_factory)):
    """Close an unfinished interview without a report or progress credit."""
    sid = _valid_session_id(session_id)
    persistence = factory(MODE)
    engine = _load_owned(persistence, sid)
    try:
        return engine.abandon()
    except DialoguePersistenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
