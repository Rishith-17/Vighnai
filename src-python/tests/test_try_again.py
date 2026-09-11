"""
Tests for Try Again Engine.
"""

import json
from unittest.mock import MagicMock

import pytest

from app.engines.try_again import TryAgainEngine, TryAgainAttempt


@pytest.fixture
def mock_llm():
    llm = MagicMock()
    llm.single_prompt.return_value = json.dumps({
        "improved": True,
        "score_before": 4,
        "score_after": 8,
        "feedback": "Much better! You corrected the preposition.",
        "remaining_issues": [],
    })
    return llm


@pytest.fixture
def engine(mock_llm):
    return TryAgainEngine(llm=mock_llm)


class TestGetCorrection:
    def test_returns_correction_info(self, engine):
        mistake = {
            "original": "I am good in programming",
            "correction": "I am good at programming",
            "explanation": "Use 'good at' for skills",
        }
        result = engine.get_correction(mistake)
        assert result["original"] == "I am good in programming"
        assert result["correction"] == "I am good at programming"
        assert result["explanation"] == "Use 'good at' for skills"
        assert result["tts_text"] == "I am good at programming"
        assert "Try saying" in result["instruction"]

    def test_handles_empty_mistake(self, engine):
        result = engine.get_correction({})
        assert result["original"] == ""
        assert result["correction"] == ""


class TestEvaluateAttempt:
    def test_exact_match_is_improved(self, engine):
        result = engine.evaluate_attempt(
            original="I am good in programming",
            correction="I am good at programming",
            new_attempt="I am good at programming",
        )
        assert result.improved is True
        assert result.score_after >= 8

    def test_close_match_is_improved(self, engine):
        result = engine.evaluate_attempt(
            original="I am good in programming",
            correction="I am good at programming",
            new_attempt="I am good at programming.",  # extra period
        )
        assert result.improved is True

    def test_llm_evaluation_for_partial_fix(self, engine, mock_llm):
        mock_llm.single_prompt.return_value = json.dumps({
            "improved": True,
            "score_before": 4,
            "score_after": 7,
            "feedback": "You fixed the preposition but added a new error.",
            "remaining_issues": ["minor verb tense issue"],
        })

        result = engine.evaluate_attempt(
            original="I am good in programming",
            correction="I am good at programming",
            new_attempt="I was good at programming",  # different but fixed main issue
        )
        assert result.improved is True
        assert result.feedback == "You fixed the preposition but added a new error."
        assert len(result.remaining_issues) == 1

    def test_not_improved(self, engine, mock_llm):
        mock_llm.single_prompt.return_value = json.dumps({
            "improved": False,
            "score_before": 4,
            "score_after": 4,
            "feedback": "You made the same mistake again. Focus on using 'at' instead of 'in'.",
            "remaining_issues": ["preposition still wrong"],
        })

        result = engine.evaluate_attempt(
            original="I am good in programming",
            correction="I am good at programming",
            new_attempt="I am good in programming",  # no change
        )
        assert result.improved is False
        assert result.score_after == 4

    def test_handles_malformed_llm_response(self):
        bad_llm = MagicMock()
        bad_llm.single_prompt.return_value = "Not JSON at all"
        engine = TryAgainEngine(llm=bad_llm)

        result = engine.evaluate_attempt(
            original="test",
            correction="test corrected",
            new_attempt="something else",
        )
        assert isinstance(result, TryAgainAttempt)
        assert result.improved is False

    def test_result_contains_all_fields(self, engine, mock_llm):
        result = engine.evaluate_attempt(
            original="He go to school",
            correction="He goes to school",
            new_attempt="He goes to school every day",
        )
        # Close match should trigger
        assert result.original_text == "He go to school"
        assert result.correction == "He goes to school"
        assert result.new_attempt == "He goes to school every day"


class TestCloseMatch:
    def test_identical_strings(self, engine):
        assert engine._is_close_match("hello world", "hello world") is True

    def test_case_insensitive(self, engine):
        assert engine._is_close_match("Hello World", "hello world") is True

    def test_trailing_period(self, engine):
        assert engine._is_close_match("I am good at programming.", "I am good at programming") is True

    def test_very_different_strings(self, engine):
        assert engine._is_close_match("completely different", "not even close") is False

    def test_short_strings_need_exact_match(self, engine):
        assert engine._is_close_match("hi", "hey") is False
