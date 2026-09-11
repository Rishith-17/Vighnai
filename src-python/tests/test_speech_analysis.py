"""
Tests for speech_analysis transcript heuristics (no audio needed).
"""

from app.speech_analysis import analyze_audio, _pace_verdict, SpeechMetrics


def test_filler_and_hedging_detection():
    transcript = "Um, so like I think this is basically the main point, you know."
    m = analyze_audio(b"", transcript, src_ext="webm")
    assert m.filler_count >= 4  # um, so, like, basically, you know
    assert "um" in m.filler_words_found
    assert m.hedging_count >= 1  # "i think"
    assert m.word_count > 0


def test_stumble_detection():
    transcript = "the the project was was really good"
    m = analyze_audio(b"", transcript, src_ext="webm")
    assert m.stumble_count >= 2


def test_pace_verdict_bands():
    assert _pace_verdict(90) == "slow"
    assert _pace_verdict(130) == "good"
    assert _pace_verdict(200) == "fast"
    assert _pace_verdict(0) == "unknown"


def test_wpm_fallback_without_duration():
    # No audio → duration 0 → wpm falls back to neutral estimate
    m = analyze_audio(b"", "one two three four five", src_ext="webm")
    assert m.word_count == 5
    assert m.words_per_minute > 0


def test_prompt_summary_is_string():
    m = SpeechMetrics(duration_seconds=30, word_count=60, words_per_minute=120,
                      pace_verdict="good", filler_count=3, filler_words_found=["um", "like"])
    s = m.summary_for_prompt()
    assert "wpm" in s
    assert "Filler words" in s
