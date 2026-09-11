"""
Resume Interview Mode API routes.

Flow:
- POST /api/resume-interview/upload   → parse resume, store artifact
- POST /api/resume-interview/start    → begin interview (resume-specific opening)
- POST /api/resume-interview/message  → answer (audio → STT → next question)
- POST /api/resume-interview/{id}/end → strict 0-100 scoring report
"""

from fastapi import APIRouter, UploadFile, File, Form, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session as DBSession

from app.database import get_db
from app.document_parser import (
    extract_resume_text_local,
    build_parsed_resume,
    is_image_filename,
    DocumentParseError,
    MIN_RESUME_TEXT_CHARS,
)
from app.repositories import DocumentArtifactRepository
from app.sarvam_client import SarvamClient
from app.resume_ocr import ocr_resume_pdf, ocr_resume_image
from app.engines.resume_interview import ResumeInterviewEngine

router = APIRouter(prefix="/api/resume-interview", tags=["resume_interview"])

# Active engine instances keyed by session_id
_active_engines: dict[int, ResumeInterviewEngine] = {}

MAX_UPLOAD_BYTES = 25 * 1024 * 1024


@router.post("/upload")
async def upload_resume(
    file: UploadFile = File(...),
    db: DBSession = Depends(get_db),
):
    """
    Parse an uploaded resume and store it as an artifact.

    Supports .pdf, .docx, .txt, and image formats (.png/.jpg/.jpeg/...).
    If the local text extraction finds little/no text (image-based or scanned
    resume), falls back to OCR via Sarvam Parse.
    """
    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Empty file.")
    if len(file_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File too large (max 25 MB).")

    filename = file.filename or "resume.pdf"

    # 1) Try local extraction (fast, free). Unsupported formats raise here.
    try:
        text = extract_resume_text_local(file_bytes, filename)
    except DocumentParseError as e:
        raise HTTPException(status_code=400, detail=str(e))

    used_ocr = False
    ocr_provider = "none"
    ext = (filename.rsplit(".", 1)[-1].lower() if "." in filename else "")
    is_image = is_image_filename(filename)
    is_pdf = ext == "pdf"

    # 2) OCR fallback ONLY for formats that can be image-based (PDF, images).
    #    Text formats (.txt/.docx) are inherently text — accept any content.
    #    Provider strategy (Tesseract-first with Sarvam fallback) is handled
    #    inside ocr_resume_* per the RESUME_OCR_PROVIDER config.
    if len(text) < MIN_RESUME_TEXT_CHARS and (is_pdf or is_image):
        try:
            if is_image:
                result = await ocr_resume_image(file_bytes, filename=filename)
            else:
                result = await ocr_resume_pdf(file_bytes, filename=filename)
            ocr_text = result.text
            provider = result.provider
        except Exception:
            ocr_text = ""
            provider = "none"

        if ocr_text and len(ocr_text) >= len(text):
            text = ocr_text
            used_ocr = True
            ocr_provider = provider

    # 3) Decide if we have enough to proceed.
    #    - PDF/image: require the OCR minimum (they should have real content).
    #    - txt/docx: any non-empty text is acceptable.
    min_needed = MIN_RESUME_TEXT_CHARS if (is_pdf or is_image) else 1
    if len(text.strip()) < min_needed:
        if is_pdf or is_image:
            detail = (
                "Couldn't read enough text from this resume, even with OCR. "
                "Try a clearer scan, a higher-resolution image, or a text-based PDF/DOCX."
            )
        else:
            detail = "No text found in the file."
        raise HTTPException(status_code=400, detail=detail)

    parsed = build_parsed_resume(text, filename)

    artifact = DocumentArtifactRepository.create(
        db,
        doc_type="resume",
        filename=filename,
        parsed_content=parsed.to_dict(),
    )

    return {
        "artifact_id": artifact.id,
        "filename": filename,
        "sections": list(parsed.sections.keys()),
        "char_count": len(parsed.full_text),
        "used_ocr": used_ocr,
        "ocr_provider": ocr_provider,
    }


class StartInterviewRequest(BaseModel):
    artifact_id: int


@router.post("/start")
def start_interview(request: StartInterviewRequest, db: DBSession = Depends(get_db)):
    """Start a resume-driven interview."""
    engine = ResumeInterviewEngine(db)
    try:
        result = engine.start_from_resume(request.artifact_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    _active_engines[result["session_id"]] = engine
    return result


@router.post("/message")
async def interview_message(
    audio: UploadFile = File(...),
    session_id: str = Form(...),
    db: DBSession = Depends(get_db),
):
    """Process the candidate's spoken answer and return the next question."""
    sid = int(session_id) if session_id.isdigit() else None
    engine = _active_engines.get(sid) if sid else None
    if not engine:
        raise HTTPException(status_code=404, detail="Interview session not found.")

    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file.")

    filename = audio.filename or "recording.webm"
    src_ext = "webm" if filename.endswith(".webm") else (
        filename.rsplit(".", 1)[-1] if "." in filename else "webm"
    )
    user_text = await _transcribe(audio_bytes, filename)

    from app.audio_transcribe import is_meaningful_utterance
    if not is_meaningful_utterance(user_text):
        # Silence/noise — no phantom answer; client keeps listening.
        return {"user_text": "", "response_text": "", "audio_base64": ""}

    result = engine.send_message(user_text, audio_bytes=audio_bytes, src_ext=src_ext)
    result["user_text"] = user_text
    result["audio_base64"] = ""  # frontend uses local TTS
    return result


@router.post("/{session_id}/end")
def end_interview(session_id: int, db: DBSession = Depends(get_db)):
    """Finalize the interview and return the strict scoring report."""
    engine = _active_engines.pop(session_id, None)
    if not engine:
        raise HTTPException(status_code=404, detail="Interview session not found.")
    return engine.end()


async def _transcribe(audio_bytes: bytes, filename: str) -> str:
    """Transcribe audio via Sarvam, chunking long recordings as needed."""
    from app.audio_transcribe import transcribe_audio

    return await transcribe_audio(audio_bytes, filename)
