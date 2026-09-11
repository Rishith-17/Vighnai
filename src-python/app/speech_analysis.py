"""
Speech delivery analysis (advanced, zero extra API cost).

Combines:
- Real audio timing via ffmpeg (duration + silence/pause detection)
- Transcript heuristics (filler words, stumbles/restarts, hedging, garbled words)

to produce human-feeling metrics for pace, fluency, and likely pronunciation
issues. These metrics are fed into the LLM scorer so grammar/pronunciation/pace
feedback is grounded in real numbers rather than guesses.

True phoneme-level pronunciation scoring would require a specialized speech
model (e.g. Azure Pronunciation Assessment). This module approximates it from
signals we already have: garbled/low-confidence words, repeated restarts, and
speaking rate.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field, asdict


# Common English filler words / phrases
FILLER_WORDS = [
    "um", "uh", "erm", "ah", "hmm", "like", "basically", "actually",
    "literally", "you know", "i mean", "sort of", "kind of", "so",
    "well", "okay", "right", "yeah",
]

# Hedging / low-confidence phrases
HEDGING_PHRASES = [
    "i think", "i guess", "maybe", "probably", "perhaps", "kind of",
    "sort of", "i'm not sure", "i suppose", "it might be",
]

# Ideal conversational/presentation pace band (words per minute)
IDEAL_WPM_LOW = 110
IDEAL_WPM_HIGH = 160


@dataclass
class SpeechMetrics:
    """Objective delivery metrics derived from audio + transcript."""
    duration_seconds: float = 0.0
    word_count: int = 0
    words_per_minute: float = 0.0
    pace_verdict: str = "unknown"          # slow | good | fast | unknown
    filler_count: int = 0
    filler_words_found: list[str] = field(default_factory=list)
    filler_rate_per_min: float = 0.0
    hedging_count: int = 0
    stumble_count: int = 0                  # repeated words / restarts
    long_pause_count: int = 0               # pauses over ~1.2s
    total_pause_seconds: float = 0.0
    likely_mispronounced: list[str] = field(default_factory=list)
    speaking_ratio: float = 0.0             # speech time / total time (0-1)

    def to_dict(self) -> dict:
        return asdict(self)

    def summary_for_prompt(self) -> str:
        """A compact, human-readable metrics block to inject into scoring prompts."""
        lines = [
            f"- Duration: {self.duration_seconds:.1f}s, Words: {self.word_count}, "
            f"Speaking rate: {self.words_per_minute:.0f} wpm ({self.pace_verdict})",
            f"- Filler words: {self.filler_count} "
            f"({self.filler_rate_per_min:.1f}/min){' — ' + ', '.join(self.filler_words_found[:8]) if self.filler_words_found else ''}",
            f"- Hedging phrases: {self.hedging_count}, Stumbles/restarts: {self.stumble_count}",
            f"- Long pauses (>1.2s): {self.long_pause_count}, "
            f"Total pause time: {self.total_pause_seconds:.1f}s, "
            f"Speaking ratio: {self.speaking_ratio:.0%}",
        ]
        if self.likely_mispronounced:
            lines.append(
                f"- Words that transcribed unclearly (possible pronunciation issues): "
                f"{', '.join(self.likely_mispronounced[:10])}"
            )
        return "\n".join(lines)


def _ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def analyze_audio(audio_bytes: bytes, transcript: str, src_ext: str = "webm") -> SpeechMetrics:
    """
    Analyze a recording + its transcript into delivery metrics.

    Duration and pauses come from ffmpeg; the rest from transcript heuristics.
    Safe to call even if ffmpeg fails (falls back to transcript-only estimates).
    """
    metrics = SpeechMetrics()

    duration, pauses = _probe_duration_and_pauses(audio_bytes, src_ext)
    metrics.duration_seconds = round(duration, 1)
    metrics.long_pause_count = sum(1 for p in pauses if p >= 1.2)
    metrics.total_pause_seconds = round(sum(pauses), 1)
    if duration > 0:
        speaking_time = max(0.0, duration - metrics.total_pause_seconds)
        metrics.speaking_ratio = round(speaking_time / duration, 2)

    _analyze_transcript(transcript, metrics)

    # Words per minute — prefer measured duration; fall back to an estimate
    if duration >= 1.0 and metrics.word_count > 0:
        metrics.words_per_minute = round(metrics.word_count / (duration / 60.0), 1)
    elif metrics.word_count > 0:
        # Assume ~140 wpm if we can't measure (neutral)
        metrics.words_per_minute = 140.0

    metrics.pace_verdict = _pace_verdict(metrics.words_per_minute)

    if duration >= 1.0:
        metrics.filler_rate_per_min = round(
            metrics.filler_count / (duration / 60.0), 1
        )
    return metrics


def _pace_verdict(wpm: float) -> str:
    if wpm <= 0:
        return "unknown"
    if wpm < IDEAL_WPM_LOW:
        return "slow"
    if wpm > IDEAL_WPM_HIGH:
        return "fast"
    return "good"


def _analyze_transcript(transcript: str, metrics: SpeechMetrics) -> None:
    text = (transcript or "").strip()
    if not text:
        return

    lower = text.lower()
    words = re.findall(r"[a-zA-Z']+", lower)
    metrics.word_count = len(words)

    # Filler words (single + multi-word)
    found_fillers: list[str] = []
    for filler in FILLER_WORDS:
        if " " in filler:
            count = lower.count(filler)
        else:
            count = sum(1 for w in words if w == filler)
        if count > 0:
            found_fillers.extend([filler] * count)
    metrics.filler_count = len(found_fillers)
    # De-duplicated display list
    metrics.filler_words_found = sorted(set(found_fillers))

    # Hedging phrases
    metrics.hedging_count = sum(lower.count(p) for p in HEDGING_PHRASES)

    # Stumbles: immediate repeated words ("the the", "i i")
    stumbles = 0
    for i in range(1, len(words)):
        if words[i] == words[i - 1] and len(words[i]) > 1:
            stumbles += 1
    # Also count self-corrections marked by short restarts (comma dashes)
    stumbles += len(re.findall(r"\b(\w+)-\1\b", lower))
    metrics.stumble_count = stumbles

    # Likely mispronounced / garbled: tokens with unusual character patterns
    # (STT tends to output odd letter clusters when it can't cleanly decode).
    likely = []
    for w in set(words):
        if len(w) >= 4 and not _looks_like_word(w):
            likely.append(w)
    metrics.likely_mispronounced = likely[:10]


def _looks_like_word(w: str) -> bool:
    """Heuristic: real English words have vowels and no long consonant runs."""
    if not re.search(r"[aeiou]", w):
        return False
    if re.search(r"[bcdfghjklmnpqrstvwxyz]{5,}", w):
        return False
    return True


def _probe_duration_and_pauses(audio_bytes: bytes, src_ext: str) -> tuple[float, list[float]]:
    """
    Return (duration_seconds, [pause_durations]) using ffmpeg silencedetect.
    Falls back to (0.0, []) if ffmpeg is unavailable or fails.
    """
    ff = _ffmpeg()
    if not audio_bytes or not ff:
        return 0.0, []

    tmpdir = tempfile.mkdtemp(prefix="speech_")
    src = os.path.join(tmpdir, f"in.{src_ext}")
    try:
        with open(src, "wb") as f:
            f.write(audio_bytes)

        proc = subprocess.run(
            [ff, "-i", src, "-af", "silencedetect=noise=-32dB:d=0.6", "-f", "null", "-"],
            capture_output=True,
        )
        stderr = proc.stderr.decode("utf-8", errors="ignore")

        # Duration from the last "time=" token
        duration = 0.0
        for token in stderr.split():
            if token.startswith("time="):
                t = token.split("=", 1)[1]
                try:
                    h, m, s = t.split(":")
                    duration = int(h) * 3600 + int(m) * 60 + float(s)
                except ValueError:
                    pass

        # Pause durations from silencedetect output
        pauses = [float(x) for x in re.findall(r"silence_duration:\s*([\d.]+)", stderr)]

        return duration, pauses
    except Exception:
        return 0.0, []
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
