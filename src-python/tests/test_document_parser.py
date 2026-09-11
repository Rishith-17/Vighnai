"""
Tests for the document parser (PPTX, PDF, DOCX, resume section detection).
"""

import io

import pytest

from app.document_parser import (
    parse_presentation,
    parse_resume,
    DocumentParseError,
)


def _make_pptx_bytes() -> bytes:
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    # Slide 1: title + content layout
    layout = prs.slide_layouts[1]
    slide = prs.slides.add_slide(layout)
    slide.shapes.title.text = "Introduction"
    body = slide.placeholders[1]
    body.text = "First point"
    body.text_frame.add_paragraph().text = "Second point"

    # Slide 2
    slide2 = prs.slides.add_slide(layout)
    slide2.shapes.title.text = "Results"
    slide2.placeholders[1].text = "We achieved 40% growth"

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _make_docx_bytes() -> bytes:
    from docx import Document

    doc = Document()
    doc.add_paragraph("Jane Doe")
    doc.add_paragraph("Experience")
    doc.add_paragraph("Software Engineer at Acme Corp (2020-2024)")
    doc.add_paragraph("Skills")
    doc.add_paragraph("Python, React, AWS")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_parse_pptx():
    data = _make_pptx_bytes()
    result = parse_presentation(data, "deck.pptx")
    assert result.slide_count == 2
    assert result.slides[0].title == "Introduction"
    assert any("First point" in b for b in result.slides[0].bullets)
    assert result.slides[1].title == "Results"


def test_parse_resume_docx():
    data = _make_docx_bytes()
    result = parse_resume(data, "resume.docx")
    assert "Software Engineer" in result.full_text
    assert "Python" in result.full_text
    # Section detection should pick up experience and skills
    assert "experience" in result.sections
    assert "skills" in result.sections


def test_parse_resume_txt():
    data = b"John Smith\nExperience\nData Scientist\nSkills\nSQL, Pandas"
    result = parse_resume(data, "resume.txt")
    assert "Data Scientist" in result.full_text
    assert "skills" in result.sections


def test_empty_file_raises():
    with pytest.raises(DocumentParseError):
        parse_presentation(b"", "deck.pptx")
    with pytest.raises(DocumentParseError):
        parse_resume(b"", "resume.pdf")


def test_unsupported_format_raises():
    with pytest.raises(DocumentParseError):
        parse_presentation(b"data", "deck.key")
    with pytest.raises(DocumentParseError):
        parse_resume(b"data", "resume.rtf")
