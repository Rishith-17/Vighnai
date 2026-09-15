"""Dedicated, durable voice-only Honsla stage-performance rehearsal API."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
import hashlib
import json
import re
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field

from app.audio_transcribe import is_meaningful_utterance, transcribe_audio
from app.azure_pronunciation import aggregate_pronunciation, assess_audio
from app.config import settings
from app.honsla_language import HonslaLanguageError, public_language_catalog, validate_language
from app.honsla_persistence import (
    HonslaClaim,
    HonslaPersistence,
    HonslaPersistenceError,
    get_honsla_persistence,
    require_brief_size,
    require_script_size,
    utf8_size,
)
from app.honsla_store import sha256_bytes, sha256_json
from app.honsla_text import EventBrief, HonslaTextError, HonslaTextService
from app.repositories import SessionEvidenceError, require_report_eligibility
from app.speech_analysis import analyze_audio

router = APIRouter(prefix="/api/honsla", tags=["honsla"])

_SUPPORTED_AUDIO = {
    "webm": {"audio/webm", "video/webm"},
    "wav": {"audio/wav", "audio/x-wav", "audio/wave"},
    "mp3": {"audio/mpeg", "audio/mp3"},
    "m4a": {"audio/mp4", "audio/x-m4a"},
    "ogg": {"audio/ogg", "application/ogg"},
}
_SUPPORTED_SCRIPT_EXTENSIONS = {".txt", ".md", ".pdf", ".docx"}
_CLIENT_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_SESSION_ID = re.compile(r"^[A-Za-z0-9._:-]{1,200}$")


class StartRequest(BaseModel):
    stage_format: Literal["anchoring", "event_hosting", "speech", "presentation"]
    selected_language: str = Field(min_length=1, max_length=40)
    practice_path: Literal["own_script", "direct_speaking", "generate_script"]


class ScriptRequest(BaseModel):
    text: str = Field(min_length=1)
    client_operation_id: str | None = Field(default=None, min_length=1, max_length=128)


class GuestDetailRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    title_or_honorific: str = Field(default="", max_length=120)
    introduction_note: str = Field(default="", max_length=300)


class SpeakerAssignmentRequest(BaseModel):
    speaker_name: str = Field(min_length=1, max_length=100)
    speaking_role: str = Field(min_length=1, max_length=120)
    responsibility: str = Field(default="", max_length=500)


class GenerateScriptRequest(BaseModel):
    client_operation_id: str = Field(min_length=1, max_length=128)
    event_title: str = Field(min_length=1, max_length=200)
    audience: str = Field(default="General audience", max_length=400)
    occasion: str = Field(default="", max_length=400)
    desired_duration_minutes: int = Field(default=3, ge=1, le=30)
    tone: str = Field(default="warm and confident", max_length=100)
    required_details: str = Field(default="", max_length=4000)
    guests: list[GuestDetailRequest] = Field(default_factory=list, max_length=12)
    speaker_assignments: list[SpeakerAssignmentRequest] = Field(default_factory=list, max_length=8)


def _client_id(value: str | None, field: str = "client_operation_id") -> str:
    normalized = str(value or uuid.uuid4().hex).strip()
    if not _CLIENT_ID.fullmatch(normalized):
        raise HTTPException(status_code=422, detail=f"{field} must be 1-128 URL-safe identifier characters.")
    return normalized


def _session_id(value: str | int) -> str | int:
    normalized = str(value or "").strip()
    if not _SESSION_ID.fullmatch(normalized):
        raise HTTPException(status_code=404, detail="Honsla rehearsal session not found.")
    return int(normalized) if normalized.isdigit() else normalized


def _not_found_or_conflict(exc: HonslaPersistenceError) -> HTTPException:
    status = 404 if "not found" in str(exc).lower() else 409
    return HTTPException(status_code=status, detail=str(exc))


def _load_or_404(persistence: HonslaPersistence, session_id: str | int):
    try:
        return persistence.load(_session_id(session_id))
    except HonslaPersistenceError as exc:
        raise HTTPException(status_code=404, detail="Honsla rehearsal session not found.") from exc


def _audio_metadata(audio: UploadFile) -> tuple[str, str]:
    filename = audio.filename or "recording.webm"
    extension = Path(filename).suffix.lower().lstrip(".")
    content_type = (audio.content_type or "").split(";", 1)[0].strip().lower()
    if extension not in _SUPPORTED_AUDIO or content_type not in _SUPPORTED_AUDIO[extension]:
        raise HTTPException(status_code=400, detail="Unsupported or mismatched audio content type.")
    return filename, extension


def _script_text_from_file(file: UploadFile, content: bytes) -> str:
    filename = file.filename or "script.txt"
    suffix = Path(filename).suffix.lower()
    if suffix not in _SUPPORTED_SCRIPT_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Unsupported script file format.")
    try:
        if suffix in {".txt", ".md"}:
            return content.decode("utf-8", errors="strict")
        if suffix == ".pdf":
            from pypdf import PdfReader
            return "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(content)).pages)
        from docx import Document
        return "\n".join(paragraph.text for paragraph in Document(BytesIO(content)).paragraphs)
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Could not extract readable text from this script file.") from exc


def _normalized_guests(items: list[GuestDetailRequest]) -> list[dict[str, str]]:
    guests = [{"name": item.name.strip(), "title_or_honorific": item.title_or_honorific.strip(), "introduction_note": item.introduction_note.strip()} for item in items]
    if any(not item["name"] for item in guests):
        raise HTTPException(status_code=422, detail="Every guest needs a name.")
    return guests


def _normalized_speakers(items: list[SpeakerAssignmentRequest]) -> list[dict[str, str]]:
    speakers = [{"speaker_name": item.speaker_name.strip(), "speaking_role": item.speaking_role.strip(), "responsibility": item.responsibility.strip()} for item in items]
    if any(not item["speaker_name"] or not item["speaking_role"] for item in speakers):
        raise HTTPException(status_code=422, detail="Every speaker assignment needs a name and role.")
    return speakers


@router.get("/languages")
def languages():
    return {"languages": public_language_catalog(), "max_script_bytes": settings.honsla_max_script_bytes}


@router.post("/start")
def start(request: StartRequest, persistence: HonslaPersistence = Depends(get_honsla_persistence)):
    try:
        language = validate_language(request.selected_language)
        session_id = persistence.create(stage_format=request.stage_format, selected_language=language.id, practice_path=request.practice_path)
    except HonslaLanguageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "session_id": session_id,
        "stage_format": request.stage_format,
        "selected_language": language.id,
        "practice_path": request.practice_path,
        "rehearsal_phase": "script_review" if request.practice_path == "generate_script" else "practice_workspace",
        "languages": public_language_catalog(),
        "max_script_bytes": settings.honsla_max_script_bytes,
    }


@router.post("/{session_id}/script")
def save_script(session_id: str, request: ScriptRequest, persistence: HonslaPersistence = Depends(get_honsla_persistence)):
    sid = _session_id(session_id)
    _load_or_404(persistence, sid)
    try:
        text = require_script_size(request.text)
        return persistence.save_script(sid, text, _client_id(request.client_operation_id))
    except HonslaPersistenceError as exc:
        status = 413 if "byte UTF-8 limit" in str(exc) else 409
        raise HTTPException(status_code=status, detail=str(exc)) from exc


@router.post("/{session_id}/script/upload")
async def upload_script(
    session_id: str,
    file: UploadFile = File(...),
    client_operation_id: str | None = Form(default=None),
    persistence: HonslaPersistence = Depends(get_honsla_persistence),
):
    sid = _session_id(session_id)
    _load_or_404(persistence, sid)
    content = await file.read(settings.honsla_max_script_file_bytes + 1)
    if len(content) > settings.honsla_max_script_file_bytes:
        raise HTTPException(status_code=413, detail="Script file exceeds the configured size limit.")
    if not content:
        raise HTTPException(status_code=400, detail="Script file is empty.")
    text = _script_text_from_file(file, content)
    if utf8_size(text.strip()) > settings.honsla_max_script_bytes:
        raise HTTPException(status_code=413, detail=f"Extracted script exceeds the configured {settings.honsla_max_script_bytes}-byte UTF-8 limit.")
    try:
        return persistence.save_script(sid, text, _client_id(client_operation_id))
    except HonslaPersistenceError as exc:
        raise _not_found_or_conflict(exc) from exc


@router.post("/{session_id}/generate-script")
async def generate_script(session_id: str, request: GenerateScriptRequest, persistence: HonslaPersistence = Depends(get_honsla_persistence)):
    sid = _session_id(session_id)
    snapshot = _load_or_404(persistence, sid)
    operation_id = _client_id(request.client_operation_id)
    claim: HonslaClaim | None = None
    try:
        language = validate_language(snapshot.selected_language)
        brief = EventBrief(
            stage_format=snapshot.stage_format,
            event_title=request.event_title.strip(), audience=request.audience.strip(), occasion=request.occasion.strip(),
            desired_duration_minutes=request.desired_duration_minutes, tone=request.tone.strip(),
            required_details=request.required_details.strip(), guests=_normalized_guests(request.guests),
            speaker_assignments=_normalized_speakers(request.speaker_assignments),
        )
        if not brief.event_title:
            raise HTTPException(status_code=422, detail="Event title cannot be blank.")
        brief_payload = require_brief_size({**brief.to_dict(), "selected_language": language.id})
        claim = persistence.claim_script_generation(sid, operation_id, sha256_json(brief_payload))
        if claim.is_replay:
            return {**dict(claim.replay_response or {}), "replayed": True}
        checkpoint = dict(claim.checkpoint or {})
        generated = dict(checkpoint.get("generated") or {})
        if not generated:
            with persistence.heartbeat(sid, claim):
                generated = await HonslaTextService().generate_script(language=language, brief=brief)
            try:
                generated["script"] = require_script_size(str(generated.get("script") or ""))
            except HonslaPersistenceError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            persistence.checkpoint_script_generation(sid, claim, brief_payload, generated)
        return persistence.complete_script_generation(sid, claim, brief_payload, generated)
    except HonslaLanguageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HonslaPersistenceError as exc:
        if claim and claim.claim_token:
            persistence.release_script_generation(sid, claim)
        status = 422 if "size limit" in str(exc) or "byte UTF-8 limit" in str(exc) else (404 if "not found" in str(exc).lower() else 409)
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    except HTTPException:
        if claim and claim.claim_token:
            persistence.release_script_generation(sid, claim)
        raise
    except HonslaTextError as exc:
        if claim and claim.claim_token:
            persistence.release_script_generation(sid, claim)
        status = 422 if "exceeds" in str(exc).lower() else 503
        raise HTTPException(status_code=status, detail=str(exc) if status == 422 else "Script generation is temporarily unavailable. Please retry.") from exc
    except Exception as exc:
        if claim and claim.claim_token:
            persistence.release_script_generation(sid, claim)
        raise HTTPException(status_code=503, detail="Script generation is temporarily unavailable. Please retry.") from exc


@router.post("/{session_id}/enter-practice")
def enter_practice(
    session_id: str,
    client_operation_id: str | None = Query(default=None),
    persistence: HonslaPersistence = Depends(get_honsla_persistence),
):
    sid = _session_id(session_id)
    _load_or_404(persistence, sid)
    try:
        return persistence.transition_phase(sid, "practice_workspace", _client_id(client_operation_id))
    except HonslaPersistenceError as exc:
        raise _not_found_or_conflict(exc) from exc


@router.post("/{session_id}/return-to-review")
def return_to_review(
    session_id: str,
    client_operation_id: str | None = Query(default=None),
    persistence: HonslaPersistence = Depends(get_honsla_persistence),
):
    sid = _session_id(session_id)
    _load_or_404(persistence, sid)
    try:
        return persistence.transition_phase(sid, "script_review", _client_id(client_operation_id))
    except HonslaPersistenceError as exc:
        raise _not_found_or_conflict(exc) from exc


@router.post("/message")
async def record_section(
    audio: UploadFile = File(...),
    session_id: str = Form(...),
    client_section_id: str = Form(...),
    persistence: HonslaPersistence = Depends(get_honsla_persistence),
):
    sid = _session_id(session_id)
    snapshot = _load_or_404(persistence, sid)
    section_id = _client_id(client_section_id, "client_section_id")
    filename, extension = _audio_metadata(audio)
    audio_bytes = await audio.read(settings.honsla_max_audio_bytes + 1)
    if len(audio_bytes) > settings.honsla_max_audio_bytes:
        raise HTTPException(status_code=413, detail="Recording exceeds the configured size limit.")
    if not audio_bytes:
        raise HTTPException(status_code=400, detail="Empty audio file.")
    claim: HonslaClaim | None = None
    try:
        language = validate_language(snapshot.selected_language)
        claim = persistence.claim_section(sid, section_id, sha256_bytes(audio_bytes))
        if claim.is_replay:
            return {**dict(claim.replay_response or {}), "replayed": True}
        checkpoint = dict(claim.checkpoint or {})
        transcript = checkpoint.get("transcript")
        if transcript is None:
            with persistence.heartbeat(sid, claim):
                transcript = await transcribe_audio(audio_bytes, filename, language.sarvam_stt_code)
            persistence.checkpoint_transcript(sid, claim, str(transcript))

        metrics = checkpoint.get("local_metrics")
        meaningful = is_meaningful_utterance(str(transcript))
        if metrics is None:
            metrics = analyze_audio(
                audio_bytes, str(transcript), src_ext=extension,
                max_seconds=settings.honsla_max_audio_seconds, timeout_seconds=60,
            ).to_dict() if meaningful else {}
            persistence.checkpoint_analysis(sid, claim, local_metrics=metrics)

        pronunciation = checkpoint.get("pronunciation")
        if pronunciation is None:
            pronunciation = {"eligibility": "unsupported", "status": "unsupported", "source": None, "reason": "selected_language"}
            if language.pronunciation_eligible:
                with persistence.heartbeat(sid, claim):
                    pronunciation = assess_audio(audio_bytes, extension)
                pronunciation["eligibility"] = "eligible"
                pronunciation["source"] = "azure_speech" if pronunciation.get("status") != "unavailable" else None
            persistence.checkpoint_analysis(sid, claim, pronunciation=pronunciation)

        response = {
            "recorded": meaningful,
            "user_text": str(transcript) if meaningful else "",
            "metrics": dict(metrics),
            "pronunciation_evidence": dict(pronunciation),
        }
        return persistence.complete_section(sid, claim, response)
    except HonslaLanguageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HonslaPersistenceError as exc:
        if claim and claim.claim_token:
            persistence.release_section(sid, claim)
        status = 422 if "exceeds the supported" in str(exc) else (404 if "not found" in str(exc).lower() else 409)
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    except HTTPException:
        if claim and claim.claim_token:
            persistence.release_section(sid, claim)
        raise
    except Exception as exc:
        if claim and claim.claim_token:
            persistence.release_section(sid, claim)
        raise HTTPException(status_code=503, detail="Speech processing is temporarily unavailable. Please retry.") from exc


@router.get("/{session_id}/state")
def get_state(session_id: str, persistence: HonslaPersistence = Depends(get_honsla_persistence)):
    return _load_or_404(persistence, _session_id(session_id)).public_state()


@router.post("/{session_id}/abandon")
def abandon(
    session_id: str,
    persistence: HonslaPersistence = Depends(get_honsla_persistence),
):
    sid = _session_id(session_id)
    _load_or_404(persistence, sid)
    try:
        return persistence.abandon(sid)
    except HonslaPersistenceError as exc:
        raise _not_found_or_conflict(exc) from exc


@router.post("/{session_id}/finish")
async def finish(session_id: str, persistence: HonslaPersistence = Depends(get_honsla_persistence)):
    sid = _session_id(session_id)
    snapshot = _load_or_404(persistence, sid)
    claim: HonslaClaim | None = None
    try:
        claim = persistence.claim_finalization(sid)
        if claim.is_replay:
            return {**dict(claim.replay_response or {}), "replayed": True}
        if snapshot.rehearsal_phase != "practice_workspace":
            raise HTTPException(status_code=422, detail="Enter the practice workspace and complete a rehearsal before requesting a report. No report was saved.")
        language = validate_language(snapshot.selected_language)
        sections, transcript_entries, metrics = persistence.durable_evidence(sid)
        try:
            require_report_eligibility(transcript_entries, speaking_duration_seconds=float(metrics.get("duration_seconds") or 0.0), minimum_turns=1)
        except SessionEvidenceError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        checkpoint = dict(claim.checkpoint or {})
        report = dict(checkpoint.get("final_report") or {})
        if not report:
            transcript = "\n".join(str(entry.get("text") or "") for entry in transcript_entries).strip()
            script = snapshot.own_script or snapshot.generated_script or ""
            pronunciation = {"eligibility": "unsupported", "status": "unsupported", "source": None, "reason": "selected_language"}
            if language.pronunciation_eligible:
                pronunciation_items = []
                for section in sections:
                    item = dict(section.get("pronunciation_evidence") or {})
                    item["section_id"] = section.get("client_section_id")
                    pronunciation_items.append(item)
                pronunciation = aggregate_pronunciation(pronunciation_items) if pronunciation_items else {"eligibility": "eligible", "status": "unavailable", "source": None, "reason": "not_available"}
                pronunciation["eligibility"] = "eligible"
            with persistence.heartbeat(sid, claim):
                generated = await HonslaTextService().evaluate_report(
                    language=language, stage_format=snapshot.stage_format, practice_path=snapshot.practice_path,
                    transcript=transcript, script=script, metrics=metrics, pronunciation_evidence=pronunciation,
                )
            scorecards = {key: {"value": value, "source": f"{generated['provider']}_text_evaluation" if value is not None else None, "status": "available" if value is not None else "unavailable"} for key, value in generated["category_scores"].items()}
            report = {
                "session_id": sid, "mode": "honsla_rehearsal", "report_language": generated["report_language"],
                "stage_format": snapshot.stage_format, "practice_path": snapshot.practice_path,
                "summary": generated["summary"], "strengths": generated["strengths"],
                "delivery_feedback": generated["delivery_feedback"], "improvement_guidance": generated["improvement_guidance"],
                "stage_format_feedback": generated["stage_format_feedback"], "stronger_lines": generated["stronger_lines"],
                "confidence_note": generated["confidence_note"], "scorecards": scorecards, "metrics": metrics,
                "pronunciation_evidence": pronunciation,
                "provider_status": {"status": "completed", "provider": generated["provider"]},
                "retention_expires_at": snapshot.retention_expires_at,
                "retention_expires_epoch": snapshot.retention_expires_epoch,
            }
            persistence.checkpoint_finalization(sid, claim, report)
        return persistence.finalize(sid, claim, report)
    except HonslaLanguageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except HonslaPersistenceError as exc:
        if claim and claim.claim_token:
            persistence.release_finalization(sid, claim)
        raise _not_found_or_conflict(exc) from exc
    except HTTPException:
        if claim and claim.claim_token:
            persistence.release_finalization(sid, claim)
        raise
    except HonslaTextError as exc:
        if claim and claim.claim_token:
            persistence.release_finalization(sid, claim)
        raise HTTPException(status_code=503, detail="Report guidance is temporarily unavailable. Please retry.") from exc
    except Exception as exc:
        if claim and claim.claim_token:
            persistence.release_finalization(sid, claim)
        raise HTTPException(status_code=503, detail="Report guidance is temporarily unavailable. Please retry.") from exc
