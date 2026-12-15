"""Map audio time to score time.

The timemap Verovio gives us follows the tempo written in the score. A real recording drifts from
that (rubato, ritardando, a different tempo). A `TimeWarp` is a piecewise-linear map built from
anchors "measure N starts at audio second S", which is how fine synchronisation is done.
"""

from __future__ import annotations

import json
from bisect import bisect_right
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from .score import Score


def interp(x: float, xs: list[float], ys: list[float]) -> float:
    """Piecewise-linear interpolation; outside the range, extend the nearest segment."""
    if len(xs) == 1:
        return ys[0] + (x - xs[0])
    i = min(max(bisect_right(xs, x) - 1, 0), len(xs) - 2)
    span = xs[i + 1] - xs[i]
    return ys[i] + (x - xs[i]) * (ys[i + 1] - ys[i]) / span


@dataclass
class TimeWarp:
    score_t: list[float]  # strictly increasing
    audio_t: list[float]  # strictly increasing

    def __post_init__(self) -> None:
        for name, seq in (("score", self.score_t), ("audio", self.audio_t)):
            if any(b <= a for a, b in pairwise(seq)):
                raise ValueError(f"anchors must be strictly increasing in {name} time")

    def to_score(self, audio_time: float) -> float:
        return interp(audio_time, self.audio_t, self.score_t)

    def to_audio(self, score_time: float) -> float:
        return interp(score_time, self.score_t, self.audio_t)


def load_anchors(path: str | Path) -> list[tuple[str | int, float]]:
    """Read a JSON list like [{"measure": 1, "time": 0.4}, {"measure": 9, "time": 17.2},
    {"end": 41.0}]. Measures are numbered from 1 in playback order."""
    anchors: list[tuple[str | int, float]] = []
    for item in json.loads(Path(path).read_text()):
        if "measure" in item:
            anchors.append((int(item["measure"]), float(item["time"])))
        elif "end" in item:
            anchors.append(("end", float(item["end"])))
        else:
            raise ValueError(f"bad anchor: {item!r}")
    return anchors


def build_warp(
    score: Score,
    *,
    audio_duration: float | None = None,
    offset: float = 0.0,
    fit: bool = False,
    anchors: list[tuple[str | int, float]] | None = None,
) -> TimeWarp:
    """Default: audio follows the written tempo, starting `offset` seconds in.
    `fit`: stretch the score to span the audio exactly. `anchors`: fine sync, overrides both."""
    if anchors:
        measure_start = [e.t for e in score.events if e.measure_id]
        pairs: list[tuple[float, float]] = []
        for key, audio_s in anchors:
            if key == "end":
                pairs.append((score.duration, audio_s))
            else:
                if not 1 <= key <= len(measure_start):
                    raise ValueError(f"anchor measure {key} out of range 1..{len(measure_start)}")
                pairs.append((measure_start[key - 1], audio_s))
        pairs.sort()
        return TimeWarp([p[0] for p in pairs], [p[1] for p in pairs])

    end = audio_duration if (fit and audio_duration) else offset + score.duration
    return TimeWarp([0.0, score.duration], [offset, end])
