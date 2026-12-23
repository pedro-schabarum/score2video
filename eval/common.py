"""Shared helpers for the evaluation scripts: run the sync like `score2video sync` does and
summarise errors. Not part of the package; see eval/README.md."""

from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from score2video import autosync
from score2video.autosync import SR, decode_mono, suggest_anchors

if os.environ.get("S2V_TWO_PASS") == "1":  # the two-pass chroma DTW on every piece, to test it
    autosync.BANDED_CELLS = 0
# S2V_SET="FINAL_COUNT=1,FINAL_QUIET=1.5": try other values of the sync's constants
for item in filter(None, os.environ.get("S2V_SET", "").split(",")):
    name, _, value = item.partition("=")
    old = getattr(autosync, name.strip())
    setattr(
        autosync,
        name.strip(),
        type(old)(float(value))
        if not isinstance(old, bool)
        else value.strip() not in ("0", "", "false"),
    )
from score2video.score import load_score
from score2video.sync import _attack_times, build_warp


@dataclass
class Run:
    score: object
    warp: object
    result: object
    seconds: float  # time taken by suggest_anchors

    def attacks(self) -> np.ndarray:
        return np.array([t for m in _attack_times(self.score) for t in m])


def cut_audio(src: Path, dst: Path, start: float = 0.0, end: float | None = None) -> Path:
    """Mono wav at the sync's sample rate, `start`..`end` seconds of `src` (cached)."""
    if not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        cmd = ["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", str(src)]
        if end is not None:
            cmd += ["-t", f"{end - start:.3f}"]
        cmd += ["-ac", "1", "-ar", str(SR), str(dst)]
        subprocess.run(cmd, check=True)
    return dst


def run_sync(score_path: Path, audio_path: Path) -> Run:
    score = load_score(score_path)
    y = decode_mono(audio_path)
    t0 = time.perf_counter()
    result = suggest_anchors(score, y)
    seconds = time.perf_counter() - t0
    warp = build_warp(score, anchors=result.anchors)
    return Run(score, warp, result, seconds)


def summary(err: np.ndarray) -> dict:
    """Errors in seconds -> median and p90 in ms, share under 100 and 200 ms."""
    err = np.abs(np.asarray(err, float))
    if not len(err):
        return {"n": 0}
    return {
        "n": len(err),
        "median_ms": round(float(np.median(err)) * 1000, 1),
        "p90_ms": round(float(np.percentile(err, 90)) * 1000, 1),
        "under100": round(float(np.mean(err < 0.1)), 3),
        "under200": round(float(np.mean(err < 0.2)), 3),
    }
