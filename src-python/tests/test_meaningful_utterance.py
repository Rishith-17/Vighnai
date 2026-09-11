"""Tests for the silence/noise transcript guard."""

from app.audio_transcribe import is_meaningful_utterance


def test_rejects_empty_and_whitespace():
    assert not is_meaningful_utterance("")
    assert not is_meaningful_utterance("   ")
    assert not is_meaningful_utterance("\n\t")


def test_rejects_punctuation_and_single_char():
    assert not is_meaningful_utterance(".")
    assert not is_meaningful_utterance("...")
    assert not is_meaningful_utterance("?")
    assert not is_meaningful_utterance("a")  # single letter
    assert not is_meaningful_utterance("- ,")


def test_accepts_real_words():
    assert is_meaningful_utterance("Hi")
    assert is_meaningful_utterance("Hello there")
    assert is_meaningful_utterance("I built a payments API.")
    assert is_meaningful_utterance("ok.")  # 2 letters
