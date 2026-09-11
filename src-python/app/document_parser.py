"""
Document Parser.

Extracts structured content from uploaded documents:
- Presentations (PPTX, PDF) → a list of slides with title, bullets, notes, text
- Resumes (PDF, DOCX, TXT) → full text plus lightly detected sections

All parsing is done LOCALLY (no external API), so there is no token/API cost
for extraction. Parsed content is capped to keep downstream LLM prompts within
reasonable token limits.
"""

from __future__ import annotations

import io
import os
from dataclasses import dataclass, field, asdict
from typing import Optional


# Caps to keep LLM prompts within token limits
MAX_SLIDES = 60
MAX_CHARS_PER_SLIDE = 2000
MAX_RESUME_CHARS = 12000


class DocumentParseError(Exception):
    """Raised when a document cannot be parsed."""


@dataclass
class Slide:
    """A single slide/page from a presentation."""
    index: int          # 1-based slide number
    title: str = ""
    bullets: list[str] = field(default_factory=list)
    notes: str = ""
    text: str = ""      # Full combined text of the slide

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ParsedPresentation:
    """Result of parsing a presentation document."""
    filename: str
    slide_count: int
    slides: list[Slide] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "filename": self.filename,
            "slide_count": self.slide_count,
            "slides": [s.to_dict() for s in self.slides],
        }


@dataclass
class ParsedResume:
    """Result of parsing a resume document."""
    filename: str
    full_text: str
    sections: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "filename": self.filename,
            "full_text": self.full_text,
            "sections": self.sections,
        }


def _ext(filename: str) -> str:
    return os.path.splitext(filename or "")[1].lower().lstrip(".")


def _truncate(text: str, limit: int) -> str:
    if len(text) > limit:
        return text[:limit] + "\n...[truncated]"
    return text


# ──────────────────────────────────────────────
# Presentation Parsing
# ──────────────────────────────────────────────


def parse_presentation(file_bytes: bytes, filename: str) -> ParsedPresentation:
    """
    Parse a presentation file into a list of slides.

    Supports PPTX (native slides) and PDF (each page treated as a slide).
    """
    if not file_bytes:
        raise DocumentParseError("Empty file.")

    ext = _ext(filename)

    if ext == "pptx":
        return _parse_pptx(file_bytes, filename)
    elif ext == "pdf":
        return _parse_pdf_as_slides(file_bytes, filename)
    elif ext == "ppt":
        raise DocumentParseError(
            "Legacy .ppt format is not supported. Please save as .pptx or .pdf."
        )
    else:
        raise DocumentParseError(
            f"Unsupported presentation format: '.{ext}'. Use .pptx or .pdf."
        )


def _parse_pptx(file_bytes: bytes, filename: str) -> ParsedPresentation:
    """Extract slides from a PPTX file using python-pptx."""
    from pptx import Presentation

    try:
        prs = Presentation(io.BytesIO(file_bytes))
    except Exception as e:
        raise DocumentParseError(f"Could not read PowerPoint file: {e}")

    slides: list[Slide] = []

    for idx, slide in enumerate(prs.slides, start=1):
        if idx > MAX_SLIDES:
            break

        title = ""
        bullets: list[str] = []
        text_parts: list[str] = []

        # Title (if present)
        try:
            if slide.shapes.title and slide.shapes.title.text:
                title = slide.shapes.title.text.strip()
        except Exception:
            pass

        # All text frames → bullets/body text
        for shape in slide.shapes:
            if not shape.has_text_frame:
                continue
            for para in shape.text_frame.paragraphs:
                line = "".join(run.text for run in para.runs).strip()
                if not line:
                    line = (para.text or "").strip()
                if line and line != title:
                    bullets.append(line)
                if line:
                    text_parts.append(line)

        # Speaker notes
        notes = ""
        try:
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
                notes = (slide.notes_slide.notes_text_frame.text or "").strip()
        except Exception:
            pass

        combined = "\n".join(text_parts)
        if notes:
            combined += f"\n[Speaker notes]: {notes}"
        combined = _truncate(combined, MAX_CHARS_PER_SLIDE)

        slides.append(
            Slide(
                index=idx,
                title=title or f"Slide {idx}",
                bullets=bullets[:20],
                notes=_truncate(notes, MAX_CHARS_PER_SLIDE),
                text=combined,
            )
        )

    if not slides:
        raise DocumentParseError("No slides found in the presentation.")

    return ParsedPresentation(
        filename=filename,
        slide_count=len(slides),
        slides=slides,
    )


def _parse_pdf_as_slides(file_bytes: bytes, filename: str) -> ParsedPresentation:
    """Treat each PDF page as a slide."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(file_bytes))
    except Exception as e:
        raise DocumentParseError(f"Could not read PDF file: {e}")

    slides: list[Slide] = []

    for idx, page in enumerate(reader.pages, start=1):
        if idx > MAX_SLIDES:
            break
        try:
            raw = page.extract_text() or ""
        except Exception:
            raw = ""
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        title = lines[0] if lines else f"Slide {idx}"
        bullets = lines[1:21]
        combined = _truncate("\n".join(lines), MAX_CHARS_PER_SLIDE)

        slides.append(
            Slide(
                index=idx,
                title=title[:120] or f"Slide {idx}",
                bullets=bullets,
                notes="",
                text=combined,
            )
        )

    if not slides:
        raise DocumentParseError(
            "No extractable text found in the PDF. It may be image-only/scanned."
        )

    return ParsedPresentation(
        filename=filename,
        slide_count=len(slides),
        slides=slides,
    )


# ──────────────────────────────────────────────
# Resume Parsing
# ──────────────────────────────────────────────


# Common resume section headers used for light section detection
_RESUME_SECTION_KEYWORDS = [
    "summary", "objective", "experience", "work experience", "employment",
    "education", "skills", "technical skills", "projects", "certifications",
    "achievements", "awards", "publications", "languages", "interests",
]


def parse_resume(file_bytes: bytes, filename: str) -> ParsedResume:
    """
    Parse a resume file into full text and lightly detected sections.

    Supports PDF, DOCX, and TXT.
    """
    if not file_bytes:
        raise DocumentParseError("Empty file.")

    ext = _ext(filename)

    if ext == "pdf":
        text = _extract_pdf_text(file_bytes)
    elif ext == "docx":
        text = _extract_docx_text(file_bytes)
    elif ext == "txt":
        text = file_bytes.decode("utf-8", errors="ignore")
    elif ext == "doc":
        raise DocumentParseError(
            "Legacy .doc format is not supported. Please save as .docx or .pdf."
        )
    else:
        raise DocumentParseError(
            f"Unsupported resume format: '.{ext}'. Use .pdf, .docx, or .txt."
        )

    text = text.strip()
    if not text:
        raise DocumentParseError(
            "No extractable text found. The file may be image-only/scanned."
        )

    return build_parsed_resume(text, filename)


# Below this length, local extraction is considered "thin" and OCR should be
# attempted (a real resume has far more text than this).
MIN_RESUME_TEXT_CHARS = 80


def extract_resume_text_local(file_bytes: bytes, filename: str) -> str:
    """
    Try to extract resume text using LOCAL parsers only (no OCR).

    Returns the extracted text (possibly empty). Does NOT raise for empty
    results — the caller decides whether to fall back to OCR. Still raises
    DocumentParseError for genuinely unsupported formats.
    """
    if not file_bytes:
        raise DocumentParseError("Empty file.")

    ext = _ext(filename)

    if ext == "pdf":
        try:
            text = _extract_pdf_text(file_bytes)
        except DocumentParseError:
            text = ""  # unreadable text layer → let OCR try
    elif ext == "docx":
        text = _extract_docx_text(file_bytes)
    elif ext == "txt":
        text = file_bytes.decode("utf-8", errors="ignore")
    elif ext in ("png", "jpg", "jpeg", "webp", "bmp", "tiff"):
        # Images have no text layer — OCR handles these entirely.
        return ""
    elif ext == "doc":
        raise DocumentParseError(
            "Legacy .doc format is not supported. Please save as .docx or .pdf."
        )
    else:
        raise DocumentParseError(
            f"Unsupported resume format: '.{ext}'. Use .pdf, .docx, .txt, or an image."
        )

    return (text or "").strip()


def build_parsed_resume(text: str, filename: str) -> ParsedResume:
    """Construct a ParsedResume from already-extracted text."""
    text = _truncate(text.strip(), MAX_RESUME_CHARS)
    sections = _detect_sections(text)
    return ParsedResume(
        filename=filename,
        full_text=text,
        sections=sections,
    )


def is_image_filename(filename: str) -> bool:
    return _ext(filename) in ("png", "jpg", "jpeg", "webp", "bmp", "tiff")


def _extract_pdf_text(file_bytes: bytes) -> str:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(file_bytes))
    except Exception as e:
        raise DocumentParseError(f"Could not read PDF file: {e}")

    parts = []
    for page in reader.pages:
        try:
            parts.append(page.extract_text() or "")
        except Exception:
            continue
    return "\n".join(parts)


def _extract_docx_text(file_bytes: bytes) -> str:
    from docx import Document

    try:
        doc = Document(io.BytesIO(file_bytes))
    except Exception as e:
        raise DocumentParseError(f"Could not read Word file: {e}")

    parts = [p.text for p in doc.paragraphs if p.text and p.text.strip()]

    # Include table cell text (skills are often in tables)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                if cell.text and cell.text.strip():
                    parts.append(cell.text.strip())

    return "\n".join(parts)


def _detect_sections(text: str) -> dict[str, str]:
    """
    Lightly split resume text into sections based on common headers.
    This is best-effort — the full_text is always the source of truth.
    """
    sections: dict[str, str] = {}
    current = "header"
    buffer: list[str] = []

    for line in text.splitlines():
        stripped = line.strip()
        low = stripped.lower().rstrip(":").strip()
        if low in _RESUME_SECTION_KEYWORDS and len(stripped) < 40:
            # Flush previous section
            if buffer:
                sections[current] = "\n".join(buffer).strip()
            current = low
            buffer = []
        else:
            buffer.append(line)

    if buffer:
        sections[current] = "\n".join(buffer).strip()

    return sections
