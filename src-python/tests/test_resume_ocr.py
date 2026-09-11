"""
Tests for the resume OCR route fallback path (provider-aware).

The provider-aware OCR functions (ocr_resume_pdf / ocr_resume_image) are mocked
so no Tesseract/Sarvam is needed. We verify:
- image-only PDF (no text layer) → OCR fallback populates text + reports provider
- image upload (PNG) → OCR fallback
- OCR yields nothing → clear 400
- normal text PDF/txt → no OCR needed (fast path)
- unsupported format rejected
"""

import io

import pytest
from fastapi.testclient import TestClient

import main
from app.routes import resume_interview as ri_route
from app.resume_ocr import OCRResult


def _image_only_pdf() -> bytes:
    from PIL import Image

    img = Image.new("RGB", (600, 800), (250, 250, 250))
    buf = io.BytesIO()
    img.save(buf, format="PDF")
    return buf.getvalue()


def _png_bytes() -> bytes:
    from PIL import Image

    img = Image.new("RGB", (600, 800), (255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


OCR_RESUME_TEXT = (
    "Jane Doe\nSenior Backend Engineer\n"
    "Experience: Built a payments API at Acme handling 10k requests per second.\n"
    "Skills: Python, AWS, PostgreSQL, Docker.\nEducation: BSc Computer Science."
)


@pytest.fixture()
def client(monkeypatch):
    async def fake_ocr_pdf(pdf_bytes, filename="document.pdf"):
        return OCRResult(OCR_RESUME_TEXT, "tesseract")

    async def fake_ocr_image(image_bytes, filename="image.png"):
        return OCRResult(OCR_RESUME_TEXT, "tesseract")

    monkeypatch.setattr(ri_route, "ocr_resume_pdf", fake_ocr_pdf)
    monkeypatch.setattr(ri_route, "ocr_resume_image", fake_ocr_image)
    return TestClient(main.app)


def test_image_only_pdf_uses_ocr(client):
    files = {"file": ("resume.pdf", _image_only_pdf(), "application/pdf")}
    r = client.post("/api/resume-interview/upload", files=files)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["used_ocr"] is True
    assert data["ocr_provider"] == "tesseract"
    assert data["char_count"] >= 80


def test_image_upload_uses_ocr(client):
    files = {"file": ("resume.png", _png_bytes(), "image/png")}
    r = client.post("/api/resume-interview/upload", files=files)
    assert r.status_code == 200, r.text
    assert r.json()["used_ocr"] is True


def test_ocr_empty_gives_clear_error(client, monkeypatch):
    async def empty_ocr(*a, **k):
        return OCRResult("", "none")

    monkeypatch.setattr(ri_route, "ocr_resume_image", empty_ocr)
    monkeypatch.setattr(ri_route, "ocr_resume_pdf", empty_ocr)

    files = {"file": ("resume.png", _png_bytes(), "image/png")}
    r = client.post("/api/resume-interview/upload", files=files)
    assert r.status_code == 400
    assert "OCR" in r.json()["detail"] or "couldn't read" in r.json()["detail"].lower()


def test_text_pdf_skips_ocr(client, monkeypatch):
    called = {"ocr": False}

    async def should_not_call(*a, **k):
        called["ocr"] = True
        return OCRResult("", "none")

    monkeypatch.setattr(ri_route, "ocr_resume_pdf", should_not_call)
    monkeypatch.setattr(ri_route, "ocr_resume_image", should_not_call)

    resume = (
        b"John Smith\nExperience\nData Scientist at Globex 2019-2024\n"
        b"Built ML pipelines and dashboards.\nSkills\nPython, SQL, Pandas, TensorFlow"
    )
    files = {"file": ("resume.txt", resume, "text/plain")}
    r = client.post("/api/resume-interview/upload", files=files)
    assert r.status_code == 200, r.text
    assert r.json()["used_ocr"] is False
    assert called["ocr"] is False


def test_unsupported_format_rejected(client):
    files = {"file": ("resume.rtf", b"some bytes here", "application/rtf")}
    r = client.post("/api/resume-interview/upload", files=files)
    assert r.status_code == 400
