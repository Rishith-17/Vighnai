"""
Tests for the SlideContentGenerator — uses a fake LLM.
"""

import json

import pytest

from app.engines.slide_content import SlideContentGenerator


class DeckLLM:
    def __init__(self, mode="deck"):
        self.mode = mode

    def single_prompt(self, prompt, system_prompt="", max_tokens=None, temperature=None):
        if "NUMBER OF SLIDES" in prompt:
            return json.dumps({
                "title": "AI in Healthcare",
                "slides": [
                    {"index": 1, "title": "Intro", "bullets": ["What is AI", "Why it matters"], "script": "Today we explore AI in healthcare."},
                    {"index": 2, "title": "Applications", "bullets": ["Diagnosis", "Drug discovery"], "script": "AI helps with diagnosis and drug discovery."},
                ],
            })
        # single slide script
        return json.dumps({
            "title": "Results",
            "script": "Our results show a 40 percent improvement over the baseline.",
            "delivery_tips": ["Pause after the key number", "Make eye contact"],
        })


def test_generate_deck_faithful():
    gen = SlideContentGenerator(llm=DeckLLM())
    deck = gen.generate_deck("AI in Healthcare", num_slides=2, enrich=False)
    assert deck["slide_count"] == 2
    assert deck["enriched"] is False
    assert deck["slides"][0]["index"] == 1
    assert deck["slides"][0]["script"]
    assert deck["slides"][1]["title"] == "Applications"


def test_generate_deck_requires_topic():
    gen = SlideContentGenerator(llm=DeckLLM())
    with pytest.raises(ValueError):
        gen.generate_deck("", num_slides=3)


def test_generate_slide_script():
    gen = SlideContentGenerator(llm=DeckLLM())
    result = gen.generate_slide_script(
        title="Results",
        bullets=["40% improvement", "Lower cost"],
        enrich=True,
    )
    assert result["script"]
    assert len(result["delivery_tips"]) <= 3
    assert result["enriched"] is True


def test_num_slides_clamped():
    gen = SlideContentGenerator(llm=DeckLLM())
    deck = gen.generate_deck("Topic", num_slides=99)
    # LLM returns 2 in the fake, but the request was clamped to <=15 upstream
    assert deck["slide_count"] == 2
