"""
Resume OCR with a cost-efficient, accurate provider strategy.

Two OCR providers:
- Tesseract (local, free, offline). PDFs are rasterized with pypdfium2, images
  are OCR'd directly. Great for most resumes at zero cost.
- Sarvam OCR (hosted, paid, higher accuracy on messy/design-heavy images).

Provider selection (settings.resume_ocr_provider):
- "auto"      → Tesseract first; only call Sarvam when the local result is
                thin/low-quality (below settings.resume_ocr_min_chars). This
                keeps cost near zero while staying accurate on hard images.
- "tesseract" → local only (never spends money).
- "sarvam"    → Sarvam first, Tesseract as backup if Sarvam is unavailable.

Everything degrades gracefully: if a provider is missing/unavailable (e.g.
Sarvam OCR not enabled on the plan → 404), we fall back to the other one.

Tesseract must be installed on the system (auto-detected on Windows, or set
TESSERACT_CMD). Sarvam requires SARVAM_API_KEY and an OCR-enabled plan.
"""

from __future__ import annotations

import io
import os
import shutil
from dataclasses import dataclass
from typing import Optional

from app.config import settings


MAX_OCR_PAGES = 5
# Render PDF pages at ~200 DPI for good OCR accuracy (scale = dpi/72).
_RENDER_SCALE = 200 / 72


@dataclass
class OCRResult:
    text: str
    provider: str  # "tesseract" | "sarvam" | "none"


# ──────────────────────────────────────────────
# Tesseract (local, free)
# ──────────────────────────────────────────────


def _find_tesseract() -> Optional[str]:
    """Locate the tesseract executable (env override, PATH, or common paths)."""
    env = os.environ.get("TESSERACT_CMD")
    if env and os.path.exists(env):
        return env
    on_path = shutil.which("tesseract")
    if on_path:
        return on_path
    candidates = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return None


def tesseract_available() -> bool:
    return _find_tesseract() is not None


# Backward-compatible alias
def ocr_available() -> bool:
    return tesseract_available()


def _ocr_image_obj(pil_image) -> str:
    import pytesseract

    exe = _find_tesseract()
    if exe:
        pytesseract.pytesseract.tesseract_cmd = exe
    try:
        return pytesseract.image_to_string(pil_image) or ""
    except Exception:
        return ""


def pdf_page_count(pdf_bytes: bytes) -> int:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        return len(reader.pages)
    except Exception:
        return 0


def _render_pdf_pages(pdf_bytes: bytes, max_pages: int):
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(pdf_bytes)
    try:
        n = min(len(pdf), max_pages)
        for i in range(n):
            page = pdf[i]
            bitmap = page.render(scale=_RENDER_SCALE)
            pil = bitmap.to_pil()
            yield pil
    finally:
        pdf.close()


async def tesseract_ocr_pdf(pdf_bytes: bytes) -> str:
    """OCR a PDF locally via pypdfium2 + Tesseract."""
    if not pdf_bytes or not tesseract_available():
        return ""
    parts: list[str] = []
    try:
        for pil in _render_pdf_pages(pdf_bytes, MAX_OCR_PAGES):
            text = _ocr_image_obj(pil)
            if text and text.strip():
                parts.append(text.strip())
    except Exception:
        pass
    return "\n\n".join(parts).strip()


async def tesseract_ocr_image(image_bytes: bytes) -> str:
    """OCR an image directly via Tesseract."""
    if not image_bytes or not tesseract_available():
        return ""
    try:
        from PIL import Image

        img = Image.open(io.BytesIO(image_bytes))
        if img.mode != "RGB":
            img = img.convert("RGB")
        return _ocr_image_obj(img).strip()
    except Exception:
        return ""


# ──────────────────────────────────────────────
# Sarvam OCR (hosted, paid, high accuracy)
# ──────────────────────────────────────────────


def sarvam_available() -> bool:
    """Sarvam OCR needs an API key. (Actual plan support is verified at call time.)"""
    return bool(settings.sarvam_api_key)


async def sarvam_ocr_pdf(pdf_bytes: bytes, filename: str = "document.pdf") -> str:
    """
    OCR a PDF via Sarvam Parse, page by page. Returns "" if unavailable
    (e.g. OCR not enabled on the plan → the client raises, we swallow it).
    """
    if not pdf_bytes or not sarvam_available():
        return ""

    from app.sarvam_client import SarvamClient

    client = SarvamClient()
    pages = pdf_page_count(pdf_bytes) or 1
    pages = min(pages, MAX_OCR_PAGES)

    parts: list[str] = []
    for page in range(1, pages + 1):
        try:
            text = await client.parse_pdf_page(pdf_bytes, page_number=page, filename=filename)
        except Exception:
            # Sarvam OCR unavailable (404/permission/etc.) — stop trying.
            return "\n\n".join(parts).strip()
        if text and text.strip():
            parts.append(text.strip())
    return "\n\n".join(parts).strip()


async def sarvam_ocr_image(image_bytes: bytes, filename: str = "image.png") -> str:
    """OCR an image via Sarvam by wrapping it into a single-page PDF."""
    pdf = image_to_pdf(image_bytes)
    if not pdf:
        return ""
    return await sarvam_ocr_pdf(pdf, filename="resume_image.pdf")


def image_to_pdf(image_bytes: bytes) -> bytes:
    """Convert a single image into a one-page PDF (used for Sarvam image OCR)."""
    if not image_bytes:
        return b""
    try:
        from PIL import Image

        img = Image.open(io.BytesIO(image_bytes))
        if img.mode != "RGB":
            img = img.convert("RGB")
        out = io.BytesIO()
        img.save(out, format="PDF")
        return out.getvalue()
    except Exception:
        return b""


# ──────────────────────────────────────────────
# Provider orchestration
# ──────────────────────────────────────────────


def _provider() -> str:
    p = (settings.resume_ocr_provider or "auto").lower()
    return p if p in ("auto", "tesseract", "sarvam") else "auto"


def _min_chars() -> int:
    try:
        return int(settings.resume_ocr_min_chars)
    except Exception:
        return 120


async def ocr_resume_pdf(pdf_bytes: bytes, filename: str = "document.pdf") -> OCRResult:
    """OCR an image-based resume PDF using the configured provider strategy."""
    return await _orchestrate(
        is_image=False,
        data=pdf_bytes,
        filename=filename,
    )


async def ocr_resume_image(image_bytes: bytes, filename: str = "image.png") -> OCRResult:
    """OCR a resume image using the configured provider strategy."""
    return await _orchestrate(
        is_image=True,
        data=image_bytes,
        filename=filename,
    )


async def _orchestrate(is_image: bool, data: bytes, filename: str) -> OCRResult:
    if not data:
        return OCRResult("", "none")

    provider = _provider()

    async def run_tesseract() -> str:
        return await (tesseract_ocr_image(data) if is_image else tesseract_ocr_pdf(data))

    async def run_sarvam() -> str:
        return await (
            sarvam_ocr_image(data, filename) if is_image else sarvam_ocr_pdf(data, filename)
        )

    if provider == "tesseract":
        return OCRResult(await run_tesseract(), "tesseract")

    if provider == "sarvam":
        text = await run_sarvam()
        if text:
            return OCRResult(text, "sarvam")
        # Backup to local so uploads still work if Sarvam is unavailable.
        return OCRResult(await run_tesseract(), "tesseract")

    # auto: free Tesseract first; only pay for Sarvam when the local result is
    # thin/low-quality AND Sarvam is configured.
    local_text = await run_tesseract()
    if len(local_text) >= _min_chars():
        return OCRResult(local_text, "tesseract")

    if sarvam_available():
        sarvam_text = await run_sarvam()
        if len(sarvam_text) > len(local_text):
            return OCRResult(sarvam_text, "sarvam")

    return OCRResult(local_text, "tesseract" if local_text else "none")


# ──────────────────────────────────────────────
# Backward-compatible simple wrappers (return plain text)
# ──────────────────────────────────────────────


async def ocr_pdf(pdf_bytes: bytes, filename: str = "document.pdf", client=None) -> str:
    result = await ocr_resume_pdf(pdf_bytes, filename=filename)
    return result.text


async def ocr_image(image_bytes: bytes, filename: str = "image.png", client=None) -> str:
    result = await ocr_resume_image(image_bytes, filename=filename)
    return result.text
