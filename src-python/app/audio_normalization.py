"""Bounded, temporary audio normalization for pronunciation assessment."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import wave
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


class AudioNormalizationError(ValueError):
    """A safe, client-independent audio normalization failure."""


_ALLOWED_EXTENSIONS = {"webm", "wav", "mp3", "m4a", "ogg"}


@contextmanager
def normalized_pcm_wav(
    audio_bytes: bytes,
    *,
    src_ext: str,
    max_bytes: int,
    max_seconds: float,
    timeout_seconds: float,
) -> Iterator[str]:
    """Yield a 16 kHz mono signed-16-bit WAV path and always remove it.

    Input and decoded duration are bounded. ffmpeg runs without a shell and its
    stderr is never propagated because it may contain untrusted metadata.
    """
    extension = (src_ext or "").lower().lstrip(".")
    if extension not in _ALLOWED_EXTENSIONS:
        raise AudioNormalizationError("Unsupported audio format.")
    if not audio_bytes:
        raise AudioNormalizationError("Empty audio file.")
    if len(audio_bytes) > max_bytes:
        raise AudioNormalizationError("Audio upload exceeds the configured size limit.")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise AudioNormalizationError("Audio conversion is unavailable.")

    temp_dir = tempfile.mkdtemp(prefix="fundamentals_audio_")
    source = os.path.join(temp_dir, f"input.{extension}")
    output = os.path.join(temp_dir, "normalized.wav")
    try:
        with open(source, "wb") as stream:
            stream.write(audio_bytes)
        try:
            completed = subprocess.run(
                [
                    ffmpeg,
                    "-nostdin",
                    "-y",
                    "-i",
                    source,
                    "-vn",
                    "-t",
                    str(float(max_seconds) + 0.25),
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-c:a",
                    "pcm_s16le",
                    "-f",
                    "wav",
                    output,
                ],
                capture_output=True,
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise AudioNormalizationError("Audio conversion timed out.") from exc
        if completed.returncode != 0 or not Path(output).is_file():
            raise AudioNormalizationError("Audio conversion failed.")
        try:
            with wave.open(output, "rb") as wav_file:
                if (
                    wav_file.getnchannels() != 1
                    or wav_file.getframerate() != 16000
                    or wav_file.getsampwidth() != 2
                ):
                    raise AudioNormalizationError("Audio normalization produced an invalid WAV file.")
                duration = wav_file.getnframes() / float(wav_file.getframerate())
        except (wave.Error, EOFError) as exc:
            raise AudioNormalizationError("Audio normalization produced an invalid WAV file.") from exc
        if duration <= 0 or duration > max_seconds:
            raise AudioNormalizationError("Audio duration exceeds the configured limit.")
        yield output
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
