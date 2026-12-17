"""ffmpeg glue: probe audio length and encode raw frames into an MP4."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from collections.abc import Iterable
from pathlib import Path


def require_ffmpeg() -> None:
    for tool in ("ffmpeg", "ffprobe"):
        if shutil.which(tool) is None:
            raise RuntimeError(f"{tool} not found on PATH; install ffmpeg to render videos")


def probe_duration(path: str | Path) -> float:
    out = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=nokey=1:noprint_wrappers=1", str(path),
        ],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return float(out.stdout.strip())


def encode(
    frames: Iterable[bytes],
    *,
    size: tuple[int, int],
    fps: int,
    out: str | Path,
    audio: str | Path | None = None,
    crf: int = 20,
    audio_delay: float = 0.0,
    duration: float | None = None,
) -> None:
    """Pipe raw RGB frames to ffmpeg. With audio, the video stops when the audio does."""
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{size[0]}x{size[1]}", "-r", str(fps),
        "-i", "-",
    ]  # fmt: skip
    if audio:
        if audio_delay > 0:  # the music starts after an opening card
            cmd += ["-itsoffset", f"{audio_delay:.3f}"]
        cmd += ["-i", str(audio)]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p"]
    if audio and duration:  # the video outlasts the music (an opening or closing card)
        cmd += ["-af", "apad", "-c:a", "aac", "-b:a", "192k", "-t", f"{duration:.3f}"]
    elif audio:
        cmd += ["-c:a", "aac", "-b:a", "192k", "-shortest"]
    cmd += ["-movflags", "+faststart", str(out)]

    # stderr goes to a file: a pipe nobody reads while frames are written could fill and block
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=log)
        try:
            for frame in frames:
                proc.stdin.write(frame)
            proc.stdin.close()
        except BrokenPipeError:
            pass  # ffmpeg quit early; its log explains why
        if proc.wait() != 0:
            log.seek(0)
            raise RuntimeError(f"ffmpeg failed:\n{log.read().decode(errors='replace')}")
