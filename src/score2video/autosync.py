"""Assisted synchronisation: suggest anchors by matching score attacks to audio onsets.

No machine learning, only signal processing:

1. `detect_onsets` finds note attacks in the recording (log-magnitude spectral flux).
2. `match` pairs every attack of the score with an onset of the audio. It is a Viterbi search
   in which the tempo may drift smoothly: each match predicts where the next one should be, and
   a score attack may stay unmatched (a note the detector missed) at a fixed cost.
3. `suggest_anchors` keeps only the pairs that the interpolation of their neighbours cannot
   reproduce within a tolerance, so a steady passage needs two anchors and a ritardando many.

Chroma/DTW alone is not used: it is too coarse to place a measure start within tens of
milliseconds, and onsets are what the eye notices when a note lights up.
"""

from __future__ import annotations

import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .score import Score
from .sync import Anchor, _attack_times

SR = 22050
REFINE_BACK, REFINE_FORWARD = 0.03, 0.08  # seconds an onset may be moved by the refinement
N_FFT = 2048
HOP = 256


# ------------------------------------------------------------------ audio


def decode_mono(path: str | Path, sr: int = SR) -> np.ndarray:
    """Audio file to mono float32 at `sr` Hz (.wav is read directly, the rest through ffmpeg)."""
    path = Path(path)
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as w:
                if w.getsampwidth() == 2 and w.getframerate() == sr:
                    raw = np.frombuffer(w.readframes(w.getnframes()), np.int16)
                    raw = raw.reshape(-1, w.getnchannels()).mean(axis=1)
                    return (raw / 32768.0).astype(np.float32)
        except wave.Error:
            pass
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"],
        capture_output=True,
        check=True,
    )
    return np.frombuffer(out.stdout, np.float32).copy()


@dataclass(frozen=True)
class Onsets:
    times: np.ndarray  # seconds
    strength: np.ndarray  # 0..1, relative to the strongest onsets


def detect_onsets(y: np.ndarray, sr: int = SR) -> Onsets:
    """Note attacks as peaks of the positive spectral flux."""
    if len(y) < N_FFT * 2:
        return Onsets(np.zeros(0), np.zeros(0))
    window = np.hanning(N_FFT).astype(np.float32)
    n_frames = 1 + (len(y) - N_FFT) // HOP
    frames = np.lib.stride_tricks.as_strided(
        y, (n_frames, N_FFT), (y.strides[0] * HOP, y.strides[0])
    )
    keep = slice(0, int(8000 / sr * N_FFT))  # attacks are broadband; ignore the top octaves
    mag = np.abs(np.fft.rfft(frames * window, axis=1))[:, keep]
    logmag = np.log1p(30.0 * mag)
    flux = np.maximum(np.diff(logmag, axis=0, prepend=logmag[:1]), 0).sum(axis=1)

    # a note's onset reaches the middle of the analysis window a little after it starts
    smooth = np.convolve(flux, np.ones(3) / 3, mode="same")
    local = np.convolve(smooth, np.ones(86) / 86, mode="same")  # ~0.9 s
    floor = max(float(np.percentile(smooth, 95)) * 0.08, 1e-6)
    threshold = np.maximum(local * 1.4, floor)
    peaks = []
    radius = 4
    for k in range(radius, len(smooth) - radius):
        w = smooth[k - radius : k + radius + 1]
        if smooth[k] == w.max() and smooth[k] > threshold[k] and smooth[k] > w[0]:
            peaks.append(k)
    if not peaks:
        return Onsets(np.zeros(0), np.zeros(0))
    k = np.array(peaks)
    # parabolic refinement of the peak position
    a, b, c = smooth[k - 1], smooth[k], smooth[k + 1]
    denom = a - 2 * b + c
    shift = np.where(np.abs(denom) > 1e-9, 0.5 * (a - c) / np.where(denom == 0, 1, denom), 0.0)
    times = (k + np.clip(shift, -0.5, 0.5)) * HOP / sr + N_FFT * 0.25 / sr
    times = _refine(y, times, sr)
    strength = smooth[k] / max(float(np.percentile(smooth[k], 90)), 1e-9)
    return Onsets(times, np.clip(strength, 0, 1))


def _refine(y: np.ndarray, times: np.ndarray, sr: int) -> np.ndarray:
    """Correct the systematic lateness or earliness of the detected onsets.

    The spectral flux peak is only good to about a window length, and it comes early for low
    notes. For each onset the amplitude envelope tells when the level really starts to climb;
    the median of those moves is applied to every onset. A single shift (not one per note) keeps
    the onsets as regular as the detector made them, which is what keeps the anchors few."""
    box = max(int(0.004 * sr), 1)
    env = np.convolve(np.abs(y), np.ones(box) / box, mode="same")
    moves = []
    for t in times:
        a, b = int((t - 0.10) * sr), int((t + 0.06) * sr)
        if a < 0 or b > len(env):
            continue
        seg = env[a:b]
        lead = int(0.06 * sr)
        base = float(seg[: int(0.05 * sr)].min())  # what was sounding before the attack
        peak = float(seg[lead:].max())
        if peak <= base * 1.3 + 1e-6:
            continue
        top = int(np.argmax(seg[lead:])) + lead
        below = np.nonzero(seg[:top] <= base + 0.2 * (peak - base))[0]
        if len(below):
            moves.append((a + below[-1] + 1) / sr - t)
    if len(moves) < 5:
        return times
    shift = float(np.clip(np.median(moves), -REFINE_BACK, REFINE_FORWARD))
    return times + shift


# ------------------------------------------------------------------ matching

SKIP_COST = 4.0  # an unmatched score attack, in units of 50 ms of misplacement
MAX_SKIP = 3  # score attacks that may be skipped in a row
WINDOW = 0.35  # seconds around the predicted position where an onset may match
SIGMA = 0.05
HOLD_COST = 7.0  # a held note (fermata, breath): the next attack comes late, by any amount
MAX_HOLD = 8.0  # seconds of extra waiting that a hold may add
BEAM = 200  # candidate onsets kept per score attack; keeps long pieces linear in time


@dataclass(frozen=True)
class Match:
    score_t: float
    audio_t: float
    index: int  # position in the list of score attacks


def _prune(cands: dict) -> dict:
    """Keep the BEAM cheapest candidates (beam search): the rest never win in practice."""
    if len(cands) <= BEAM:
        return cands
    return dict(sorted(cands.items(), key=lambda kv: kv[1][0])[:BEAM])


def _viterbi(
    score_t: np.ndarray, onsets: Onsets, rate0: float, lead: float
) -> tuple[float, list[Match]]:
    n, times = len(score_t), onsets.times
    # states[i]: {onset j: (cost, previous (i, j) or None, rate)}
    states: list[dict[int, tuple[float, tuple[int, int] | None, float]]] = [{} for _ in range(n)]
    first = float(times[0]) if len(times) else 0.0
    for i in range(min(MAX_SKIP + 1, n)):
        for j in np.where(times < first + lead + score_t[i] * rate0 + 1.0)[0]:
            cost = i * SKIP_COST + 0.5 * (times[j] - first) / SIGMA * 0.1 - 0.5 * onsets.strength[j]
            states[i][int(j)] = (cost, None, rate0)
    states[0] = _prune(states[0])

    for i in range(1, n):
        for back in range(1, MAX_SKIP + 2):
            p = i - back
            if p < 0:
                break
            ds = score_t[i] - score_t[p]
            for jp, (cost_p, _, rate) in states[p].items():
                pred = times[jp] + ds * rate
                lo, hi = np.searchsorted(times, [pred - WINDOW, pred + WINDOW])
                for j in range(max(lo, jp + 1), hi):
                    dev = abs(times[j] - pred) / SIGMA
                    cost = cost_p + dev + (back - 1) * SKIP_COST - 0.5 * onsets.strength[j]
                    cur = states[i].get(j)
                    if cur is None or cost < cur[0]:
                        observed = (times[j] - times[jp]) / ds
                        weight = ds / (ds + 0.6)
                        new_rate = float(np.clip(rate + weight * (observed - rate), 0.4, 2.5))
                        states[i][j] = (cost, (p, jp), new_rate)
                if back == 1:  # held: the next attack is later than any tempo could explain
                    end = np.searchsorted(times, pred + MAX_HOLD)
                    for j in range(max(hi, jp + 1), end):
                        cost = cost_p + HOLD_COST - 0.5 * onsets.strength[j]
                        cur = states[i].get(j)
                        if cur is None or cost < cur[0]:
                            states[i][j] = (cost, (p, jp), rate)  # the tempo is not changed by it
        states[i] = _prune(states[i])

    best: tuple[float, int, int] | None = None
    for i in range(max(n - MAX_SKIP - 1, 0), n):
        for j, (cost, _, _) in states[i].items():
            total = cost + (n - 1 - i) * SKIP_COST
            if best is None or total < best[0]:
                best = (total, i, j)
    if best is None:
        return float("inf"), []
    total, i, j = best
    path: list[Match] = []
    node: tuple[int, int] | None = (i, j)
    while node is not None:
        ii, jj = node
        path.append(Match(float(score_t[ii]), float(times[jj]), ii))
        node = states[ii][jj][1]
    path.reverse()
    return total, path


def match(
    score_t: np.ndarray,
    onsets: Onsets,
    *,
    rates: tuple[float, ...] = (1.0,),
    lead: float = 5.0,
) -> list[Match]:
    """Best pairing of score attacks with onsets, trying each starting tempo ratio
    (audio seconds per score second) and keeping the cheapest."""
    if len(score_t) < 2 or len(onsets.times) < 2:
        return []
    best_cost, best = float("inf"), []
    for rate in rates:
        cost, path = _viterbi(score_t, onsets, rate, lead)
        # fewer unmatched attacks is better even if the raw cost is similar
        cost -= 0.5 * len(path)
        if path and cost < best_cost:
            best_cost, best = cost, path
    return best


# ------------------------------------------------------------------ anchors


def _simplify(points: list[Match], tol: float) -> list[Match]:
    """Douglas-Peucker on (score time, audio time): keep points the line between their
    neighbours misses by more than `tol` seconds."""
    if len(points) <= 2:
        return points
    s = np.array([p.score_t for p in points])
    a = np.array([p.audio_t for p in points])
    line = a[0] + (s - s[0]) * (a[-1] - a[0]) / max(s[-1] - s[0], 1e-9)
    err = np.abs(a - line)
    k = int(np.argmax(err))
    if err[k] <= tol:
        return [points[0], points[-1]]
    left = _simplify(points[: k + 1], tol)
    right = _simplify(points[k:], tol)
    return left[:-1] + right


@dataclass
class SyncResult:
    anchors: list[Anchor]
    matched: int
    total: int  # score attacks
    onsets: int
    median_offset: float  # audio minus written time, at the start of the piece (seconds)
    max_drift: float  # largest gap between the audio and the written tempo (seconds)
    rate_spread: tuple[float, float]  # slowest and fastest local tempo ratio


def suggest_anchors(
    score: Score,
    audio: str | Path | np.ndarray,
    *,
    tolerance: float = 0.03,
    rates: tuple[float, ...] | None = None,
    audio_duration: float | None = None,
) -> SyncResult:
    """Anchors that make the score follow the recording; see the module docstring."""
    y = decode_mono(audio) if not isinstance(audio, np.ndarray) else audio
    duration = audio_duration or len(y) / SR
    onsets = detect_onsets(y)

    labelled: list[tuple[float, int, int]] = []  # (score time, measure, note)
    for m, times in enumerate(_attack_times(score), start=1):
        labelled += [(t, m, k) for k, t in enumerate(times, start=1)]
    labelled.sort()
    score_t = np.array([t for t, _, _ in labelled])

    if rates is None:
        ratio = duration / max(score.duration, 1e-9)
        rates = tuple(sorted({1.0, round(ratio, 3), 0.8, 1.25}))
    path = match(score_t, onsets, rates=rates)
    if len(path) < 2:
        raise ValueError("could not match the audio to the score (too few onsets found)")

    kept = _simplify(path, tolerance)
    anchors = [Anchor(p.audio_t, labelled[p.index][1], labelled[p.index][2]) for p in kept]
    s = np.array([p.score_t for p in path])
    a = np.array([p.audio_t for p in path])
    drift = np.abs((a - a[0]) - (s - s[0]))
    local = np.diff(a) / np.maximum(np.diff(s), 1e-9)
    early = path[: max(len(path) // 5, 2)]
    return SyncResult(
        anchors=anchors,
        matched=len(path),
        total=len(labelled),
        onsets=len(onsets.times),
        median_offset=float(np.median([p.audio_t - p.score_t for p in early])),
        max_drift=float(drift.max()),
        rate_spread=(float(np.percentile(local, 5)), float(np.percentile(local, 95))),
    )


def anchors_to_json(anchors: list[Anchor]) -> list[dict]:
    return [
        {"measure": a.measure, "note": a.note, "time": round(a.time, 3)}
        if a.measure is not None
        else {"end": round(a.time, 3)}
        for a in anchors
    ]
