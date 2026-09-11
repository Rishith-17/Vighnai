"""
Project Presentation & Defense API routes.

- GET  /api/project-defense/panels           → panel-type catalog
- POST /api/project-defense/start             → begin from project form
- POST /api/project-defense/message           → spoken presentation chunk (audio)
- POST /api/project-defense/{id}/grill/start  → generate adversarial questions
- POST /api/project-defense/{id}/grill/answer → answer (audio → follow-up)
- POST /api/project-defense/{id}/finish       → strict report + poke-holes
"""

from typing import Optional

from fastapi import APIRouter, UploadFile, File, Form, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session as DBSession

from app.database import get_db
from app.engines.project_defense import ProjectDefenseEngine, list_panel_types

router = APIRouter(prefix="/api/project-defense", tags=["project_defense"])

_active_engines: dict[int, ProjectDefenseEngine] = {}


@router.get("/panels")
def panels():
    return {"panels": list_panel_types()}


class ProjectInfo(BaseModel):
    title: str = ""
    problem: str = ""
    solution: str = ""
    tech: str = ""
    role: str = ""
    results: str = ""
    notes: str = ""


class StartRequest(BaseModel):
    project: ProjectInfo
    panel_type: str = "technical"
    intensity: int = 3


@router.post("/start")
def start(request: StartRequest, db: DBSession = Depends(get_db)):
    engine = ProjectDefenseEngine(db)
    result = engine.start(
        project_info=request.project.model_dump(),
        panel_type=request.panel_type,
        intensity=request.intensity,
    )
    _active_engines[result["session_id"]] = engine
    return result


async def _transcribe_and_check(audio: UploadFile) -> Optional[str]:
    audio_bytes = await audio.read()
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file.")
    filename = audio.filename or "recording.webm"
    src_ext = "webm" if filename.endswith(".webm") else (
        filename.rsplit(".", 1)[-1] if "." in filename else "webm"
    )
    from app.audio_transcribe import transcribe_audio, is_meaningful_utterance
    text = await transcribe_audio(audio_bytes, filename)
    if not is_meaningful_utterance(text):
        return None
    return text, audio_bytes, src_ext  # type: ignore


@router.post("/message")
async def presentation_message(
    audio: UploadFile = File(...),
    session_id: str = Form(...),
    db: DBSession = Depends(get_db),
):
    sid = int(session_id) if session_id.isdigit() else None
    engine = _active_engines.get(sid) if sid else None
    if not engine:
        raise HTTPException(status_code=404, detail="Project session not found.")

    result = await _transcribe_and_check(audio)
    if result is None:
        return {"user_text": "", "response_text": "", "audio_base64": "", "recorded": False}
    user_text, audio_bytes, src_ext = result

    out = engine.add_presentation(user_text, audio_bytes=audio_bytes, src_ext=src_ext)
    out["user_text"] = user_text
    out["response_text"] = ""
    out["audio_base64"] = ""
    return out


@router.post("/{session_id}/grill/start")
def grill_start(session_id: int, db: DBSession = Depends(get_db)):
    engine = _active_engines.get(session_id)
    if not engine:
        raise HTTPException(status_code=404, detail="Project session not found.")
    return engine.begin_grill()


@router.post("/{session_id}/grill/answer")
async def grill_answer(
    session_id: int,
    audio: UploadFile = File(...),
    db: DBSession = Depends(get_db),
):
    engine = _active_engines.get(session_id)
    if not engine:
        raise HTTPException(status_code=404, detail="Project session not found.")

    result = await _transcribe_and_check(audio)
    if result is None:
        # Silence — keep on the same question.
        return {"user_text": "", "phase": "grill", "grill_complete": False}
    user_text, audio_bytes, src_ext = result

    out = engine.answer(user_text, audio_bytes=audio_bytes, src_ext=src_ext)
    out["user_text"] = user_text
    return out


@router.post("/{session_id}/finish")
def finish(session_id: int, db: DBSession = Depends(get_db)):
    engine = _active_engines.pop(session_id, None)
    if not engine:
        raise HTTPException(status_code=404, detail="Project session not found.")
    return engine.finish()
