"""
Tests for the OCR provider orchestration logic (cost/accuracy strategy).

We patch the low-level tesseract_* and sarvam_* functions and the config to
verify auto/tesseract/sarvam behavior without any real OCR.
"""

import pytest

from app import resume_ocr
from app.resume_ocr import _orchestrate


@pytest.fixture()
def patch_ocr(monkeypatch):
    calls = {"tess": 0, "sarvam": 0}

    def make(tess_text, sarvam_text, sarvam_ok=True):
        async def fake_tess_pdf(data):
            calls["tess"] += 1
            return tess_text

        async def fake_tess_img(data):
            calls["tess"] += 1
            return tess_text

        async def fake_sarvam_pdf(data, filename="d.pdf"):
            calls["sarvam"] += 1
            return sarvam_text

        async def fake_sarvam_img(data, filename="i.png"):
            calls["sarvam"] += 1
            return sarvam_text

        monkeypatch.setattr(resume_ocr, "tesseract_ocr_pdf", fake_tess_pdf)
        monkeypatch.setattr(resume_ocr, "tesseract_ocr_image", fake_tess_img)
        monkeypatch.setattr(resume_ocr, "sarvam_ocr_pdf", fake_sarvam_pdf)
        monkeypatch.setattr(resume_ocr, "sarvam_ocr_image", fake_sarvam_img)
        monkeypatch.setattr(resume_ocr, "sarvam_available", lambda: sarvam_ok)
        return calls

    return make


def _set_provider(monkeypatch, provider, min_chars=120):
    monkeypatch.setattr(resume_ocr.settings, "resume_ocr_provider", provider)
    monkeypatch.setattr(resume_ocr.settings, "resume_ocr_min_chars", min_chars)


@pytest.mark.asyncio
async def test_auto_uses_tesseract_when_good(patch_ocr, monkeypatch):
    _set_provider(monkeypatch, "auto", min_chars=20)
    calls = patch_ocr(tess_text="x" * 50, sarvam_text="SARVAM RESULT LONGER TEXT")
    res = await _orchestrate(is_image=False, data=b"pdf", filename="r.pdf")
    assert res.provider == "tesseract"
    assert calls["sarvam"] == 0  # never paid for Sarvam — cost saved


@pytest.mark.asyncio
async def test_auto_falls_back_to_sarvam_when_thin(patch_ocr, monkeypatch):
    _set_provider(monkeypatch, "auto", min_chars=120)
    calls = patch_ocr(tess_text="short", sarvam_text="A much longer and accurate Sarvam OCR result here")
    res = await _orchestrate(is_image=True, data=b"img", filename="r.png")
    assert res.provider == "sarvam"
    assert calls["tess"] == 1 and calls["sarvam"] == 1


@pytest.mark.asyncio
async def test_auto_no_sarvam_key_stays_tesseract(patch_ocr, monkeypatch):
    _set_provider(monkeypatch, "auto", min_chars=120)
    calls = patch_ocr(tess_text="short", sarvam_text="wont be used", sarvam_ok=False)
    res = await _orchestrate(is_image=False, data=b"pdf", filename="r.pdf")
    assert res.provider == "tesseract"
    assert calls["sarvam"] == 0


@pytest.mark.asyncio
async def test_tesseract_only_never_calls_sarvam(patch_ocr, monkeypatch):
    _set_provider(monkeypatch, "tesseract")
    calls = patch_ocr(tess_text="anything", sarvam_text="nope")
    res = await _orchestrate(is_image=False, data=b"pdf", filename="r.pdf")
    assert res.provider == "tesseract"
    assert calls["sarvam"] == 0


@pytest.mark.asyncio
async def test_sarvam_first_then_tesseract_backup(patch_ocr, monkeypatch):
    _set_provider(monkeypatch, "sarvam")
    # Sarvam returns empty (e.g. plan not enabled) → backup to Tesseract
    calls = patch_ocr(tess_text="local backup text", sarvam_text="")
    res = await _orchestrate(is_image=False, data=b"pdf", filename="r.pdf")
    assert res.provider == "tesseract"
    assert res.text == "local backup text"
