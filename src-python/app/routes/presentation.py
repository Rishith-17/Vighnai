"""
Presentation Mode API routes.

Flow:
- POST /api/presentation/upload    → parse PPT/PDF, store artifact, return slides
- POST /api/presentation/start     → begin a session (full deck or single slide)
- POST /api/presentation/message   → voice delivery chunk (audio → STT → record)
- POST /api/presentation/{id}/qa/start   → generate Q&A questions
- POST /api/presentation/{id}/qa/answer  → answer a Q&A question (audio)
- POST /api/presentation/{id}/finish     → strict 0-100 scoring report
"""

from typing import Optional

from fastapi import APIRouter, UploadFile, File, Form, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session as DBSession

from app.database import get_db
from app.document_parser import parse_presentation, DocumentParseError
from app.repositories import DocumentArtifactRepository
from app.sarvam_client import SarvamClient
from app.engines.presentation import PresentationEngine
from app.engines.slide_content import SlideContentGenerator

router = APIRouter(prefix="/api/presentation", tags=["presentation"])

# Active engine instances keyed by session_id
_active_engines: dict[int, PresentationEngine] = {}

# Max upload size (25 MB)
MAX_UPLOAD_BYTES = 25 * 1024 * 1024


@router.post("/upload")
async def upload_presentation(
    file: UploadFile = File(...),
    db: DBSession = Depends(get_db),
):
    """Parse an uploaded presentation and store it as an artifact."""
    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Empty file.")
    if len(file_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File too large (max 25 MB).")

    filename = file.filename or "presentation.pptx"

    try:
        parsed = parse_presentation(file_bytes, filename)
    except DocumentParseError as e:
        raise HTTPException(status_code=400, detail=str(e))

    artifact = DocumentArtifactRepository.create(
        db,
        doc_type="presentation",
        filename=filename,
        parsed_content=parsed.to_dict(),
    )

    return {
        "artifact_id": artifact.id,
        "filename": filename,
        "slide_count": parsed.slide_count,
        "slides": [s.to_dict() for s in parsed.slides],
    }


class StartPresentationRequest(BaseModel):
    artifact_id: int
    mode: str = "full"  # "full" or "slide"
    slide_index: Optional[int] = None


@router.post("/start")
def start_presentation(request: StartPresentationRequest, db: DBSession = Depends(get_db)):
    """Start a presentation session (full deck or single slide)."""
    engine = PresentationEngine(db)
    try:
        result = engine.start_from_document(
            artifact_id=request.artifact_id,
            mode=request.mode,
            slide_index=request.slide_index,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    _active_engines[result["session_id"]] = engine
    return result


@router.post("/message")
async def presentation_message(
    audio: UploadFile = File(...),
    session_id: str = Form(...),
    db: DBSession = Depends(get_db),
):
    """
    Record a chunk of spoken delivery.
    Audio → STT (Sarvam) → silently recorded (no AI interruption).
    """
    sid = int(session_id) if session_id.isdigit() else None
    engine = _active_engines.get(sid) if sid else None
    if not engine:
        raise HTTPException(status_code=404, detail="Presentation session not found.")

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
        # Silence/noise during delivery — record nothing.
        return {"user_text": "", "response_text": "", "audio_base64": "", "recorded": False}

    result = engine.add_delivery(user_text, audio_bytes=audio_bytes, src_ext=src_ext)
    result["user_text"] = user_text
    # No AI response during delivery — silent judge
    result["response_text"] = ""
    result["audio_base64"] = ""
    return result


@router.post("/{session_id}/qa/start")
def start_qa(session_id: int, db: DBSession = Depends(get_db)):
    """Generate audience Q&A questions and return the first one."""
    engine = _active_engines.get(session_id)
    if not engine:
        raise HTTPException(status_code=404, detail="Presentation session not found.")
    return engine.begin_qa()


@router.post("/{session_id}/qa/answer")
async def answer_qa(
    session_id: int,
    audio: UploadFile = File(...),
    db: DBSession = Depends(get_db),
):
    """Record the presenter's answer to the current Q&A question."""
    engine = _active_engines.get(session_id)
    if not engine:
        raise HTTPException(status_code=404, detail="Presentation session not found.")

    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file.")

    filename = audio.filename or "recording.webm"
    user_text = await _transcribe(audio_bytes, filename)

    from app.audio_transcribe import is_meaningful_utterance
    if not is_meaningful_utterance(user_text):
        # Silence/noise — don't advance the Q&A; client keeps listening.
        return {"user_text": "", "phase": "qa", "qa_complete": False}

    result = engine.answer_qa(user_text)
    result["user_text"] = user_text
    return result


@router.post("/{session_id}/finish")
def finish_presentation(session_id: int, db: DBSession = Depends(get_db)):
    """Score the presentation strictly and return the report."""
    engine = _active_engines.pop(session_id, None)
    if not engine:
        raise HTTPException(status_code=404, detail="Presentation session not found.")
    return engine.finish()


# ── Slide content generation (content only, no .pptx) ──


class GenerateDeckRequest(BaseModel):
    topic: str
    num_slides: int = 6
    enrich: bool = False


@router.post("/generate-deck")
def generate_deck(request: GenerateDeckRequest, db: DBSession = Depends(get_db)):
    """Generate presentation content (titles, bullets, scripts) from a topic."""
    generator = SlideContentGenerator()
    try:
        deck = generator.generate_deck(
            topic=request.topic,
            num_slides=request.num_slides,
            enrich=request.enrich,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    # Store the generated deck as a presentation artifact so the user can
    # immediately present against it (same shape as an uploaded deck).
    parsed_content = {
        "filename": f"{deck['title']}.generated",
        "slide_count": deck["slide_count"],
        "slides": [
            {
                "index": s["index"],
                "title": s["title"],
                "bullets": s["bullets"],
                "notes": s.get("script", ""),
                "text": " ".join(s["bullets"]) + (" " + s.get("script", "") if s.get("script") else ""),
            }
            for s in deck["slides"]
        ],
    }
    artifact = DocumentArtifactRepository.create(
        db,
        doc_type="presentation",
        filename=parsed_content["filename"],
        parsed_content=parsed_content,
    )

    deck["artifact_id"] = artifact.id
    return deck


class GenerateSlideScriptRequest(BaseModel):
    title: str
    bullets: list[str] = []
    text: str = ""
    enrich: bool = False


@router.post("/generate-slide-script")
def generate_slide_script(request: GenerateSlideScriptRequest):
    """Generate a spoken script for a single slide from its actual content."""
    generator = SlideContentGenerator()
    return generator.generate_slide_script(
        title=request.title,
        bullets=request.bullets,
        text=request.text,
        enrich=request.enrich,
    )


async def _transcribe(audio_bytes: bytes, filename: str) -> str:
    """
    Transcribe audio via Sarvam.

    A malformed/too-short audio segment (Sarvam 400 "failed to read the file")
    is treated as an empty transcript so the session continues gracefully.
    Real service errors still surface as 502.
    """
    from app.audio_transcribe import transcribe_audio

    return await transcribe_audio(audio_bytes, filename)
