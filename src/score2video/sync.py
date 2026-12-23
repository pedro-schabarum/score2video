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


@dataclass(frozen=True)
class Anchor:
    """Pins one moment of the score to an audio time (in seconds)."""

    time: float
    measure: int | None = None  # 1-based, playback order; None means the end of the piece
    note: int = 1  # 1-based: which attack of the measure (1 = the downbeat)
    # set by a person (the web editor, or `"pin": true` in the file): a sync guided by the
    # anchors keeps it where it is and fits the rest around it
    pinned: bool = False


def load_anchors(path: str | Path) -> list[Anchor]:
    """Read a JSON list such as
    [{"measure": 1, "time": 0.4}, {"measure": 40, "note": 3, "time": 64.5}, {"end": 70.0}].
    `note` counts the attacks inside the measure, so a ritardando can be pinned note by note.
    `"pin": true` marks an anchor set by a person (see `Anchor.pinned`)."""
    return anchors_from_json(json.loads(Path(path).read_text()))


def anchors_from_json(items: list[dict]) -> list[Anchor]:
    """Anchors from the JSON list that `load_anchors` reads (already parsed)."""
    if not isinstance(items, list):
        raise ValueError("anchors must be a list")  # noqa: TRY004 (bad input, one error type)
    anchors: list[Anchor] = []
    for item in items:
        try:
            pin = item.get("pin", False)
            if not isinstance(pin, bool):
                raise TypeError
            if "measure" in item and item["measure"] is not None:
                anchor = Anchor(
                    float(item["time"]), int(item["measure"]), int(item.get("note", 1)), pin
                )
            elif "end" in item:
                anchor = Anchor(float(item["end"]), pinned=pin)
            else:
                raise KeyError
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"bad anchor: {item!r}") from None
        if anchor.time < 0:
            raise ValueError(f"bad anchor: {item!r} (negative time)")
        anchors.append(anchor)
    return anchors


def anchors_to_json(anchors: list[Anchor]) -> list[dict]:
    out = []
    for a in anchors:
        item = (
            {"measure": a.measure, "note": a.note, "time": round(a.time, 3)}
            if a.measure is not None
            else {"end": round(a.time, 3)}
        )
        if a.pinned:
            item["pin"] = True
        out.append(item)
    return out


def validate_anchors(score: Score, anchors: list[Anchor]) -> None:
    """Raise ValueError (with a message for the person who set them) unless the anchors point at
    attacks of this score and both score and audio times go forward."""
    if not anchors:
        raise ValueError("no anchors")
    build_warp(score, anchors=anchors)


def _attack_times(score: Score) -> list[list[float]]:
    """Score time of every attack, grouped by measure (playback order)."""
    measures: list[list[float]] = []
    for event in score.events:
        if event.measure_id:
            measures.append([])
        if event.on and measures and (not measures[-1] or event.t > measures[-1][-1]):
            measures[-1].append(event.t)
    return measures


def build_warp(
    score: Score,
    *,
    audio_duration: float | None = None,
    offset: float = 0.0,
    fit: bool = False,
    anchors: list[Anchor] | None = None,
) -> TimeWarp:
    """Default: audio follows the written tempo, starting `offset` seconds in.
    `fit`: stretch the score to span the audio exactly. `anchors`: fine sync, overrides both."""
    if anchors:
        attacks = _attack_times(score)
        pairs: list[tuple[float, float]] = []
        for a in anchors:
            if a.measure is None:
                pairs.append((score.duration, a.time))
                continue
            if not 1 <= a.measure <= len(attacks):
                raise ValueError(f"anchor measure {a.measure} out of range 1..{len(attacks)}")
            times = attacks[a.measure - 1]
            if not 1 <= a.note <= len(times):
                raise ValueError(
                    f"anchor note {a.note} out of range: measure {a.measure} has {len(times)}"
                )
            pairs.append((times[a.note - 1], a.time))
        pairs.sort()
        return TimeWarp([p[0] for p in pairs], [p[1] for p in pairs])

    end = audio_duration if (fit and audio_duration) else offset + score.duration
    return TimeWarp([0.0, score.duration], [offset, end])
