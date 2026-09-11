"""
Audio utilities for handling long recordings.

Sarvam's real-time speech-to-text rejects audio longer than 30 seconds.
Presentation delivery and interview answers can easily exceed that, so we
split long audio into <=30s WAV chunks with ffmpeg and transcribe each,
then join the transcripts.

Requires ffmpeg on PATH (already present in this environment).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from typing import Optional

# Keep chunks safely under Sarvam's 30s cap.
CHUNK_SECONDS = 25


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True)


def to_wav_chunks(audio_bytes: bytes, src_ext: str = "webm") -> list[bytes]:
    """
    Transcode arbitrary audio bytes to one or more <=CHUNK_SECONDS WAV chunks.

    Returns a list of WAV byte blobs (16kHz mono). If ffmpeg isn't available
    or transcoding fails, returns an empty list (caller should fall back).
    """
    if not audio_bytes or not ffmpeg_available():
        return []

    tmpdir = tempfile.mkdtemp(prefix="stt_")
    src_path = os.path.join(tmpdir, f"input.{src_ext}")
    try:
        with open(src_path, "wb") as f:
            f.write(audio_bytes)

        # Segment into WAV chunks: 16kHz mono PCM, split every CHUNK_SECONDS.
        out_pattern = os.path.join(tmpdir, "chunk_%03d.wav")
        proc = _run([
            "ffmpeg", "-y",
            "-i", src_path,
            "-ar", "16000",
            "-ac", "1",
            "-f", "segment",
            "-segment_time", str(CHUNK_SECONDS),
            out_pattern,
        ])
        if proc.returncode != 0:
            return []

        chunks: list[bytes] = []
        for name in sorted(os.listdir(tmpdir)):
            if name.startswith("chunk_") and name.endswith(".wav"):
                with open(os.path.join(tmpdir, name), "rb") as cf:
                    data = cf.read()
                    if data:
                        chunks.append(data)
        return chunks
    except Exception:
        return []
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def probe_duration_seconds(audio_bytes: bytes, src_ext: str = "webm") -> Optional[float]:
    """Best-effort duration probe via ffmpeg. Returns None if unknown."""
    if not audio_bytes or not ffmpeg_available():
        return None

    tmpdir = tempfile.mkdtemp(prefix="probe_")
    src_path = os.path.join(tmpdir, f"input.{src_ext}")
    try:
        with open(src_path, "wb") as f:
            f.write(audio_bytes)
        # Decode to null and read the reported time from stderr.
        proc = _run(["ffmpeg", "-i", src_path, "-f", "null", "-"])
        stderr = proc.stderr.decode("utf-8", errors="ignore")
        last_time = None
        for token in stderr.split():
            if token.startswith("time="):
                last_time = token.split("=", 1)[1]
        if last_time:
            h, m, s = last_time.split(":")
            return int(h) * 3600 + int(m) * 60 + float(s)
        return None
    except Exception:
        return None
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
