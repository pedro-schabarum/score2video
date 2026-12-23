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
    audio_start: float = 0.0,
    audio_length: float | None = None,
    fade_out: bool = False,
) -> None:
    """Pipe raw RGB frames to ffmpeg. With audio, the video stops when the audio does.

    `audio_start`/`audio_length` take an excerpt of the recording (with a short fade-in so the cut
    does not click, and with `fade_out` a fade at its end); `audio_delay` holds the music back
    while an opening card is shown; `duration` fixes the length when the video outlasts it."""
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{size[0]}x{size[1]}", "-r", str(fps),
        "-i", "-",
    ]  # fmt: skip
    filters = []
    if audio:
        if audio_start > 0:
            cmd += ["-ss", f"{audio_start:.3f}"]
            filters.append("afade=t=in:st=0:d=0.15")  # an excerpt cut mid-note must not click
        if audio_length is not None:
            cmd += ["-t", f"{audio_length:.3f}"]
            if fade_out:
                fade = min(1.5, audio_length / 3)
                filters.append(f"afade=t=out:st={audio_length - fade:.3f}:d={fade:.3f}")
        if audio_delay > 0:  # the music starts after an opening card
            filters.append(f"adelay={round(audio_delay * 1000)}:all=1")
        cmd += ["-i", str(audio)]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p"]
    if audio and duration:  # the video outlasts the music (opening or closing card, excerpt)
        chain = ",".join([*filters, "apad"])
        cmd += ["-af", chain, "-c:a", "aac", "-b:a", "192k", "-t", f"{duration:.3f}"]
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
        except BaseException:  # the frames stopped (cancelled, an error): no half-written video
            proc.kill()
            proc.wait()
            Path(out).unlink(missing_ok=True)
            raise
        if proc.wait() != 0:
            log.seek(0)
            raise RuntimeError(f"ffmpeg failed:\n{log.read().decode(errors='replace')}")
