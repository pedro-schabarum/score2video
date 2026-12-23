"""Assisted synchronisation: suggest anchors by matching score attacks to audio onsets.

No machine learning, only signal processing:

1. `detect_onsets` finds note attacks in the recording (log-magnitude spectral flux).
2. `match` pairs every attack of the score with an onset of the audio. It is a Viterbi search
   in which the tempo may drift smoothly: each match predicts where the next one should be, and
   a score attack may stay unmatched (a note the detector missed) at a fixed cost.
3. `suggest_anchors` keeps only the pairs that the interpolation of their neighbours cannot
   reproduce within a tolerance, so a steady passage needs two anchors and a ritardando many.

`chroma_path` aligns pitch content: chroma of the audio against chroma of the score, by dynamic
time warping. It knows roughly where the music is but is coarse (off by ~0.15 s), so it is
median-smoothed and pulled onto the onsets that can be heard. It serves twice:

- as a check and a guide. The tempo-only match is kept when chroma confirms it (a steady piece,
  where it is the most precise). When it got lost (rubato: the next attack comes earlier or later
  than any smooth tempo predicts), the match is redone inside a band around the chroma path, where
  it may drop the tempo prediction and pick up again where chroma says;
- as the answer, when too few attacks can be heard even for that (legato strings, a soft
  orchestral recording).
"""

from __future__ import annotations

import subprocess
import wave
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from itertools import pairwise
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


LEAD_SHARE = 0.4  # an onset before the music this much weaker than the loudest of the next
LEAD_NEXT = 6  # ... few onsets is the pedal, a breath or the chair, not the first note


def drop_lead_in(onsets: Onsets) -> Onsets:
    """Leave out the noise a recording has before the first note.

    Real recordings start with the pedal going down, a breath or the bench creaking; the
    matching would rather start the piece on that than pay for the wait (Bach's C major
    prelude on MAESTRO: the first anchor at 0.26 s, the first note at 1.03 s). Such onsets are
    much weaker than the music right after them; a quiet opening is weak like its neighbours."""
    i = 0
    while i < len(onsets.times) - 1 and onsets.strength[i] < LEAD_SHARE * float(
        onsets.strength[i + 1 : i + 1 + LEAD_NEXT].max()
    ):
        i += 1
    return Onsets(onsets.times[i:], onsets.strength[i:])


LEAD_MAX = 2.0  # seconds: noise before the music (pedal, breath, bench) comes right before it
LEAD_BACK = 0.5  # seconds before chroma's start where onsets count as music again


def restore_quiet_opening(raw: Onsets, kept: Onsets, music_start: float) -> Onsets:
    """Undo `drop_lead_in` when chroma (trusted) hears the music start long before the first
    onset kept: that was a quiet opening that swells later, not noise. Yule: soft strings from
    0.7 s, a swell at 13 s three times as strong; the opening was dropped and chroma's first
    twelve seconds were squeezed onto the swell (measures 2-11 in one second)."""
    if not len(kept.times) or music_start >= kept.times[0] - LEAD_MAX:
        return kept
    k = int(np.searchsorted(raw.times, music_start - LEAD_BACK))
    return Onsets(raw.times[k:], raw.strength[k:])


def detect_onsets(y: np.ndarray, sr: int = SR) -> Onsets:
    """Note attacks as peaks of the positive spectral flux."""
    if len(y) < N_FFT * 2:
        return Onsets(np.zeros(0), np.zeros(0))
    # A recording that starts right on the first note (an exported or trimmed track, ~0.05 s of
    # encoder delay) gives the first window no silence to rise from: the note went unseen and a
    # weak edge peak ~0.2 s later took its place. Silence in front lets it rise like any other.
    pad = N_FFT
    original = y
    y = np.concatenate([np.zeros(pad, np.float32), np.asarray(y, np.float32)])
    window = np.hanning(N_FFT).astype(np.float32)
    n_frames = 1 + (len(y) - N_FFT) // HOP
    frames = np.lib.stride_tricks.as_strided(
        y, (n_frames, N_FFT), (y.strides[0] * HOP, y.strides[0])
    )
    keep = slice(0, int(8000 / sr * N_FFT))  # attacks are broadband; ignore the top octaves
    flux = np.zeros(n_frames, np.float32)
    prev = None
    for a in range(0, n_frames, 2048):  # in blocks: the whole spectrogram would take ~1 GB
        mag = np.abs(np.fft.rfft(frames[a : a + 2048] * window, axis=1))[:, keep]
        logmag = np.log1p(30.0 * mag).astype(np.float32)
        before = logmag[:1] if prev is None else prev
        flux[a : a + len(logmag)] = np.maximum(np.diff(logmag, axis=0, prepend=before), 0).sum(
            axis=1
        )
        prev = logmag[-1:]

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
    times = _refine(original, times - pad / sr, sr)  # on the recording itself, as before
    strength = smooth[k] / max(float(np.percentile(smooth[k], 90)), 1e-9)
    ok = times >= 0
    return Onsets(times[ok], np.clip(strength[ok], 0, 1))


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
MAX_SKIP = 10  # score attacks that may be skipped in a row: soft passages and the pedal hide
# several notes in a row, and with fewer the matching slipped by one attack from there to the end
WINDOW = 0.35  # seconds around the predicted position where an onset may match
SIGMA = 0.05
HOLD_COST = 7.0  # a held note (fermata, breath): the next attack comes late, by any amount
MAX_HOLD = 8.0  # seconds of extra waiting that a hold may add
MIN_COVER = 0.5  # below this share of attacks matched, fall back to chroma alignment
BEAM = 200  # candidate onsets kept per score attack; keeps long pieces linear in time
GUIDE_WIN = 1.5  # seconds around the chroma guide where an onset may match
GUIDE_FREE = 0.15  # the guide's own error: deviations up to this cost nothing
GUIDE_SIGMA = 0.1  # beyond that, each 0.1 s away from the guide costs like 50 ms of misplacement
RESYNC_COST = 6.0  # leave the tempo prediction and pick up again where the guide says
TRUST_COVER = 0.9  # the tempo-only path is kept if it matches this share of the attacks...
TRUST_NEAR = 0.95  # ...and this share of its matches lies within GUIDE_WIN of the guide
GUIDE_MIN_SIMILARITY = 0.65  # below this the recording does not sound like the score's chroma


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


def _band(times: np.ndarray, guide: np.ndarray | None, i: int) -> tuple[int, int]:
    """Onsets that the chroma guide allows for score attack `i` (all of them without a guide)."""
    if guide is None:
        return 0, len(times)
    lo, hi = np.searchsorted(times, [guide[i] - GUIDE_WIN, guide[i] + GUIDE_WIN])
    return int(lo), int(hi)


def _guide_cost(t: float, guide: np.ndarray | None, i: int) -> float:
    if guide is None:
        return 0.0
    return max(abs(t - guide[i]) - GUIDE_FREE, 0.0) / GUIDE_SIGMA


START_SKIP_COST = 20.0  # per attack left out before the first one matched: real recordings
# often open slower than the rest, and starting a few attacks in used to be the cheap way out


@dataclass
class _Layer:
    """The states of one score attack, in the order the search keeps them (ties go to the
    earlier one, so the order is part of the result)."""

    j: np.ndarray  # onset index
    cost: np.ndarray
    rate: np.ndarray  # audio seconds per score second, carried forward
    prev_i: np.ndarray  # previous state (score attack, onset); -1 at the start
    prev_j: np.ndarray


_EMPTY_I = np.zeros(0, np.int64)


def _ranges(starts: np.ndarray, stops: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """All of range(starts[k], stops[k]) one after another, and the k each value came from."""
    counts = np.maximum(stops - starts, 0)
    seg = np.repeat(np.arange(len(counts)), counts)
    offset = np.cumsum(counts) - counts
    return np.arange(int(counts.sum())) - offset[seg] + starts[seg], seg


def _keep(j, cost, rate, prev_i, prev_j) -> _Layer:
    """One state per onset, as a dict updated with `if cost < old: replace` in candidate order
    would keep: the cheapest, the first one on a tie, listed where its onset first appeared;
    then the BEAM cheapest (stable, as `_prune`)."""
    if not len(j):
        return _Layer(j, cost, rate, prev_i, prev_j)
    order = np.argsort(j, kind="stable")  # by onset, candidate order kept inside each
    js, cs = j[order], cost[order]
    head = np.ones(len(js), bool)
    head[1:] = js[1:] != js[:-1]
    starts = np.flatnonzero(head)
    group = np.cumsum(head) - 1
    # the first candidate of each onset reaching its cheapest cost
    best = cs == np.minimum.reduceat(cs, starts)[group]
    pos = np.flatnonzero(best)
    win = order[pos[np.flatnonzero(np.r_[True, group[pos][1:] != group[pos][:-1]])]]
    first = order[starts]  # where each onset first appeared
    win = win[np.argsort(first, kind="stable")]
    if len(win) > BEAM:
        win = win[np.argsort(cost[win], kind="stable")[:BEAM]]
    return _Layer(j[win], cost[win], rate[win], prev_i[win], prev_j[win])


def _viterbi(
    score_t: np.ndarray,
    onsets: Onsets,
    rate0: float,
    lead: float,
    guide: np.ndarray | None = None,
) -> tuple[float, list[Match]]:
    """With a `guide` (rough audio time of every attack, from chroma) the search stays near it
    and may drop the tempo prediction to pick up again where the guide says: that is what lets
    it survive rubato, where the next attack can come earlier or later than any smooth tempo.

    Vectorised per score attack; `tests/viterbi_reference.py` keeps the plain loop it replaces
    and the tests check that both give the same path and cost."""
    n, times, strength = len(score_t), onsets.times, onsets.strength
    # where the search may start: the first few attacks, each with a cost for those left out
    start: list[dict[int, tuple[float, tuple[int, int] | None, float]]] = [{} for _ in range(n)]
    first = float(times[0]) if len(times) else 0.0
    for i in range(min(MAX_SKIP + 1, n)):
        if guide is None:
            js = np.where(times < first + lead + score_t[i] * rate0 + 1.0)[0]
        else:
            js = range(*_band(times, guide, i))
        for j in js:
            cost = i * START_SKIP_COST - 0.5 * strength[j]
            if guide is None:
                cost += 0.5 * (times[j] - first) / SIGMA * 0.1
            else:
                cost += _guide_cost(times[j], guide, i)
            start[i][int(j)] = (cost, None, rate0)
    start[0] = _prune(start[0])

    def from_start(d: dict) -> tuple[np.ndarray, ...]:
        k = len(d)
        return (
            np.fromiter(d.keys(), np.int64, k),
            np.array([v[0] for v in d.values()], np.float64),
            np.full(k, rate0, np.float64),
            np.full(k, -1, np.int64),
            np.full(k, -1, np.int64),
        )

    layers: list[_Layer] = [_Layer(*from_start(start[0]))]
    for i in range(1, n):
        g_lo, g_hi = _band(times, guide, i)
        # candidates (onset, cost, rate, previous state) in the order the plain loop tries them
        parts: list[tuple[np.ndarray, ...]] = []
        if start[i]:
            parts.append(from_start(start[i]))
        for back in range(1, MAX_SKIP + 2):
            p = i - back
            if p < 0:
                break
            prev = layers[p]
            if not len(prev.j):
                continue
            ds = score_t[i] - score_t[p]
            jp = prev.j
            pred = times[jp] + ds * prev.rate
            lo = np.searchsorted(times, pred - WINDOW)
            hi = np.searchsorted(times, pred + WINDOW)
            w_start = np.maximum(np.maximum(lo, jp + 1), g_lo)
            w_stop = np.minimum(hi, g_hi)
            if back == 1:  # per state: its window, then its hold (a fermata, a breath)
                h_end = np.minimum(np.searchsorted(times, pred + MAX_HOLD), g_hi)
                h_start = np.maximum(np.maximum(hi, jp + 1), g_lo)
                starts = np.stack([w_start, h_start], 1).ravel()
                stops = np.stack([w_stop, h_end], 1).ravel()
                j, seg = _ranges(starts, stops)
                k, hold = seg // 2, seg % 2 == 1
            else:
                j, k = _ranges(w_start, w_stop)
                hold = np.zeros(len(j), bool)
            cost_p, rate, t = prev.cost[k], prev.rate[k], times[j]
            gc = 0.0
            if guide is not None:
                gc = np.maximum(np.abs(t - guide[i]) - GUIDE_FREE, 0.0) / GUIDE_SIGMA
            dev = np.abs(t - pred[k]) / SIGMA + gc
            cost = cost_p + dev + (back - 1) * SKIP_COST - 0.5 * strength[j]
            observed = (t - times[jp[k]]) / ds
            weight = ds / (ds + 0.6)
            new_rate = np.clip(rate + weight * (observed - rate), 0.4, 2.5)
            if back == 1:
                held = cost_p + HOLD_COST - 0.5 * strength[j] + gc
                cost = np.where(hold, held, cost)
                new_rate = np.where(hold, rate, new_rate)  # the tempo is not changed by a hold
            parts.append((j, cost, new_rate, np.full(len(j), p), jp[k]))
            if guide is not None and back == 1:
                # resync from the cheapest state: any onset near the guide, tempo from the guide
                b = int(np.argmin(prev.cost))
                ds_g = max(score_t[i] - score_t[p], 1e-3)
                g_rate = float(np.clip((guide[i] - guide[p]) / ds_g, 0.4, 2.5))
                j = np.arange(max(g_lo, int(jp[b]) + 1), g_hi)
                t = times[j]
                gc = np.maximum(np.abs(t - guide[i]) - GUIDE_FREE, 0.0) / GUIDE_SIGMA
                cost = prev.cost[b] + RESYNC_COST + gc - 0.5 * strength[j]
                m = len(j)
                parts.append((j, cost, np.full(m, g_rate), np.full(m, p), np.full(m, jp[b])))
        if not parts:
            parts.append((_EMPTY_I, np.zeros(0), np.zeros(0), _EMPTY_I, _EMPTY_I))
        layers.append(_keep(*(np.concatenate(c) for c in zip(*parts))))

    best: tuple[float, int, int] | None = None
    for i in range(max(n - MAX_SKIP - 1, 0), n):
        layer = layers[i]
        if not len(layer.j):
            continue
        total = layer.cost + (n - 1 - i) * SKIP_COST
        b = int(np.argmin(total))  # the first of equals, like the loop's strict `<`
        if best is None or total[b] < best[0]:
            best = (float(total[b]), i, b)
    if best is None:
        return float("inf"), []
    total_cost, i, b = best
    path: list[Match] = []
    while True:
        layer = layers[i]
        path.append(Match(float(score_t[i]), float(times[layer.j[b]]), i))
        pi, pj = int(layer.prev_i[b]), int(layer.prev_j[b])
        if pi < 0:
            break
        i, b = pi, int(np.flatnonzero(layers[pi].j == pj)[0])
    path.reverse()
    return total_cost, path


def match(
    score_t: np.ndarray,
    onsets: Onsets,
    *,
    rates: tuple[float, ...] = (1.0,),
    lead: float = 5.0,
    guide: np.ndarray | None = None,
) -> list[Match]:
    """Best pairing of score attacks with onsets, trying each starting tempo ratio
    (audio seconds per score second) and keeping the cheapest. `guide`: see `_viterbi`."""
    if len(score_t) < 2 or len(onsets.times) < 2:
        return []
    best_cost, best = float("inf"), []
    for rate in rates:
        cost, path = _viterbi(score_t, onsets, rate, lead, guide)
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


FINAL_RISE = 1.6  # a played chord raises the level at least this much; pedal and dampers do not
FINAL_LOOKBACK = 1.5  # score seconds before the end where the search for the final chord starts
FINAL_GAP = 0.05  # seconds between the final chord and the anchors kept before it
FINAL_LOUD = 0.05  # a played chord sounds at least this share of the music's typical level


def _rise(y: np.ndarray, t: float, sr: int = SR) -> float:
    """Level just after `t` over the level just before it."""
    a, b, c = int((t - 0.12) * sr), int((t + 0.01) * sr), int((t + 0.12) * sr)
    if a < 0 or c > len(y):
        return 0.0
    before = float(np.sqrt(np.mean(np.square(y[a:b], dtype=np.float64)))) + 1e-9
    return float(np.sqrt(np.mean(np.square(y[b:c], dtype=np.float64)))) / before


def _level_after(y: np.ndarray, t: float, sr: int = SR) -> float:
    """RMS of the 0.12 s after `t`."""
    b, c = int((t + 0.01) * sr), int((t + 0.12) * sr)
    if c > len(y) or b < 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(y[b:c], dtype=np.float64))))


def _music_level(y: np.ndarray, until: float, sr: int = SR) -> float:
    """Typical RMS of the music (median of 0.1 s frames up to `until`)."""
    hop = sr // 10
    end = min(int(until * sr), len(y))
    if end < hop:
        return 0.0
    frames = y[: end - end % hop].reshape(-1, hop)
    return float(np.median(np.sqrt(np.mean(np.square(frames, dtype=np.float64), axis=1))))


def _final_chord(
    path: list[Match], score_t: np.ndarray, onsets: Onsets, y: np.ndarray
) -> list[Match]:
    """Put the last attack on the final chord.

    After a final ritardando the matching would rather leave the last attack out than wait for
    it, and the warp then carries the earlier tempo on, seconds too early; or it slips by one
    attack near the end and puts it on the pedal or the dampers going up. Both are told apart
    the same way: from a little before the end, the final chord is the last onset
    where the sound gets louder; what follows it (pedal, dampers, resonance) does not.
    On 46 MAESTRO piano recordings (scored with ASAP) the last attack went from 12 to 40 within
    50 ms of the chord; it still fails where the ending does not get louder, or where some other
    sound rises after the end."""
    n = len(score_t)
    # far enough back that a fast last figure (an arpeggio into the chord) cannot have slipped
    ref = next((p for p in reversed(path) if p.score_t <= score_t[n - 1] - FINAL_LOOKBACK), None)
    if ref is None or len(onsets.times) == 0:
        return path
    # local tempo from the last stretch of the path, to bound how far the end can be
    tail = [p for p in path if p.index <= ref.index][-10:]
    rate = 1.0
    if len(tail) >= 2 and tail[-1].score_t > tail[0].score_t:
        rate = (tail[-1].audio_t - tail[0].audio_t) / (tail[-1].score_t - tail[0].score_t)
    reach = (score_t[n - 1] - ref.score_t) * max(rate, 0.4) * 3 + MAX_HOLD
    sel = (onsets.times > ref.audio_t + FINAL_GAP) & (onsets.times <= ref.audio_t + reach)
    if not sel.any():
        return path
    # a played chord rises, and it is heard: a click in the silence after the end rises from
    # nothing but stays faint (Chopin op. 10 no. 10: 0.8% of the music's level, 6 s too late)
    floor = FINAL_LOUD * _music_level(y, ref.audio_t)
    played = [
        float(t)
        for t in onsets.times[sel]
        if _rise(y, float(t)) >= FINAL_RISE and _level_after(y, float(t)) >= floor
    ]
    if played:
        final = played[-1]
    else:  # a loud ending where the last chord does not stand out: plain tempo matching
        pred = ref.audio_t + (score_t[n - 1] - ref.score_t) * rate
        near = onsets.times[sel][np.argmin(np.abs(onsets.times[sel] - pred))]
        if abs(near - pred) > WINDOW:
            return path
        final = float(near)
    kept = [p for p in path if p.index < n - 1 and p.audio_t < final - FINAL_GAP]
    return [*kept, Match(float(score_t[n - 1]), final, n - 1)]


def _trusted(path: list[Match], guide: np.ndarray, total: int) -> bool:
    """Is the tempo-only path right? In a steady piece it is more precise than the guided one
    (the guide can sit a whole note off in an even arpeggio); in rubato it gets lost by seconds,
    and chroma shows it."""
    if len(path) < TRUST_COVER * total:
        return False
    off = np.array([abs(p.audio_t - guide[p.index]) for p in path])
    return float(np.mean(off < GUIDE_WIN)) >= TRUST_NEAR


MIN_GAP = 0.002  # seconds between anchors, so they stay apart after rounding to milliseconds


def _increasing(points: list[Match]) -> list[Match]:
    """Drop anchors that do not move forward in both score and audio time.

    A chroma path can hold still for a moment (two attacks on one audio time), and a score whose
    timemap goes backwards (a broken import) gives attacks out of order; either would make the
    time warp refuse the anchors. Rounded to the millisecond, as they are saved."""
    out: list[Match] = []
    for p in points:
        if out and (
            p.score_t <= out[-1].score_t
            or round(p.audio_t, 3) < round(out[-1].audio_t, 3) + MIN_GAP
        ):
            continue
        out.append(p)
    return out


# ------------------------------------------------------------------ pins (guided re-sync)

PIN_GAP = 0.01  # seconds an automatic anchor keeps from a pin, so neither moves when rounded


@dataclass(frozen=True)
class _Pins:
    """Anchors a person set, on the list of score attacks: they are kept as they are and the
    rest of the sync is fitted between them."""

    index: dict[int, float]  # attack index -> audio time
    end: float | None  # audio time of the end of the piece, when pinned
    score_t: np.ndarray  # score time of every pin (the end: the score's duration), increasing
    audio_t: np.ndarray


def _pins(pins: list[Anchor], labelled: list[tuple[float, int, int]], end_t: float) -> _Pins:
    where = {(m, k): i for i, (_, m, k) in enumerate(labelled)}
    index: dict[int, float] = {}
    end = None
    pairs = []
    for a in pins:
        if a.measure is None:
            end = a.time
            pairs.append((end_t, a.time))
            continue
        i = where.get((a.measure, a.note))
        if i is None:
            raise ValueError(f"pinned anchor m. {a.measure} note {a.note} is not an attack")
        index[i] = a.time
        pairs.append((labelled[i][0], a.time))
    pairs.sort()
    s = np.array([p[0] for p in pairs])
    t = np.array([p[1] for p in pairs])
    if np.any(np.diff(s) <= 0) or np.any(np.diff(t) <= 0):
        raise ValueError("pinned anchors must go forward in both score and audio time")
    return _Pins(index, end, s, t)


PIN_REACH = 3.0  # score seconds over which a pin's correction of the chroma guide fades out


def _pinned_guide(
    score_t: np.ndarray, base: np.ndarray | None, pins: _Pins, rate: float
) -> np.ndarray:
    """A rough audio time for every attack that goes through the pins exactly.

    With a chroma path (`base`), each pin corrects it around itself, fading out over
    `PIN_REACH` score seconds either side; between two pins closer than that, the two
    corrections blend. Spreading a correction all the way to the next pin did harm: pins go
    where chroma is wrong, and their corrections moved passages where it was right (Chopin
    op. 10/12, MAESTRO: more attacks over 0.5 s off with pins than without).

    Without a chroma path, the line through the pins (`rate` audio seconds per score second
    past them, when there is a single pin)."""
    ps, pa = pins.score_t, pins.audio_t
    if base is not None:
        r = pa - np.interp(ps, score_t, base)
        k = np.searchsorted(ps, score_t, side="right")  # first pin after each attack
        left, right = np.clip(k - 1, 0, len(ps) - 1), np.clip(k, 0, len(ps) - 1)
        wl = np.where(k > 0, np.clip(1 - (score_t - ps[left]) / PIN_REACH, 0, 1), 0.0)
        wr = np.where(k < len(ps), np.clip(1 - (ps[right] - score_t) / PIN_REACH, 0, 1), 0.0)
        total = wl + wr
        corr = (wl * r[left] + wr * r[right]) / np.maximum(total, 1.0)
        # between two close pins, the plain line between their corrections (exact at both)
        close = (k > 0) & (k < len(ps)) & (total >= 1.0)
        span = np.maximum(ps[right] - ps[left], 1e-9)
        lin = r[left] + (score_t - ps[left]) * (r[right] - r[left]) / span
        corr = np.where(close, lin, corr)
        return base + corr
    if len(ps) == 1:
        return pa[0] + (score_t - ps[0]) * rate
    out = np.interp(score_t, ps, pa)
    lo, hi = score_t < ps[0], score_t > ps[-1]
    out[lo] = pa[0] + (score_t[lo] - ps[0]) * (pa[1] - pa[0]) / (ps[1] - ps[0])
    out[hi] = pa[-1] + (score_t[hi] - ps[-1]) * (pa[-1] - pa[-2]) / (ps[-1] - ps[-2])
    return out


def _apply_pins(path: list[Match], score_t: np.ndarray, pins: _Pins) -> list[Match]:
    """The path with every pinned attack at its pinned time, and without the matches that
    would not fall between their pins (they lost to the person)."""
    pinned = [Match(float(score_t[i]), t, i) for i, t in pins.index.items()]
    rest = [p for p in path if p.index not in pins.index]
    merged = sorted(pinned + rest, key=lambda p: p.score_t)
    ps, pa = pins.score_t, pins.audio_t
    out: list[Match] = []
    for p in merged:
        if p.index in pins.index:
            out.append(p)
            continue
        k = int(np.searchsorted(ps, p.score_t))  # first pin after it
        lo = pa[k - 1] + PIN_GAP if k > 0 else -np.inf
        hi = pa[k] - PIN_GAP if k < len(ps) else np.inf
        if out:
            lo = max(lo, out[-1].audio_t + MIN_GAP)
        if lo < p.audio_t < hi:
            out.append(p)
    return out


def _simplify_pinned(points: list[Match], pinned: set[int], tol: float) -> list[Match]:
    """`_simplify` between pins: every pin stays an anchor."""
    cuts = [k for k, p in enumerate(points) if p.index in pinned]
    if not cuts:
        return _simplify(points, tol)
    bounds = sorted({0, *cuts, len(points) - 1})
    out: list[Match] = []
    for a, b in pairwise(bounds):
        part = _simplify(points[a : b + 1], tol)
        out += part if not out else part[1:]
    return out


# ------------------------------------------------------------------ chroma fallback

CHROMA_HOP = 0.05  # seconds per DTW frame
CHROMA_FFT = 8192  # long window: low notes need the frequency resolution
DTW_STEPS = ((1, 1, 2), (1, 2, 3), (2, 1, 3), (1, 3, 4), (3, 1, 4))  # (score, audio, weight)
SKIP_FRAME = 1.0  # cost of each audio frame left out before the first note or after the last
SMOOTH = 9  # attacks in the median filter that removes the path's stray jumps
REFINE_ROUNDS = ((0.35, 6.0), (0.2, 4.0), (0.12, 3.0))  # (onset search, correction span) s


def _audio_chroma(y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    hop = int(SR * CHROMA_HOP)
    n_frames = max(1 + (len(y) - CHROMA_FFT) // hop, 1)
    if len(y) < CHROMA_FFT:
        y = np.pad(y, (0, CHROMA_FFT - len(y)))
    frames = np.lib.stride_tricks.as_strided(
        y, (n_frames, CHROMA_FFT), (y.strides[0] * hop, y.strides[0])
    )
    freqs = np.fft.rfftfreq(CHROMA_FFT, 1 / SR)
    band = (freqs > 55) & (freqs < 2100)
    pc = np.round(69 + 12 * np.log2(freqs[band] / 440)).astype(int) % 12
    fold = np.zeros((int(band.sum()), 12), np.float32)
    fold[np.arange(len(pc)), pc] = 1
    window = np.hanning(CHROMA_FFT).astype(np.float32)
    out = np.zeros((n_frames, 12), np.float32)
    for a in range(0, n_frames, 512):  # in blocks, to keep memory small
        mag = np.abs(np.fft.rfft(frames[a : a + 512] * window, axis=1))[:, band]
        out[a : a + 512] = np.log1p(50 * mag**2 / CHROMA_FFT) @ fold
    times = (np.arange(n_frames) * hop + CHROMA_FFT / 2) / SR
    return times, out


def _score_chroma(notes: list[tuple[float, float, int]], duration: float):
    n_frames = int(duration / CHROMA_HOP) + 1
    out = np.zeros((n_frames, 12), np.float32)
    for start, length, pitch in notes:
        a = int(start / CHROMA_HOP)
        b = max(a + 1, int((start + length) / CHROMA_HOP))
        for interval, weight in ((0, 1.0), (7, 0.35), (4, 0.15)):  # with the strong overtones
            out[a:b, (pitch + interval) % 12] += weight
    return np.arange(n_frames) * CHROMA_HOP, out


ONSET_WEIGHT = 0.15  # share of the DTW cost given to the onset chroma (the rest: chroma)
ONSET_DECAY = (1.0, 0.75, 0.5, 0.25)  # frames after an attack in which it still counts
ONSET_FFT, ONSET_HOP = 4096, 512


def _decay(f: np.ndarray) -> np.ndarray:
    out = np.zeros_like(f)
    for k, w in enumerate(ONSET_DECAY):
        out[k:] += w * f[: len(f) - k]
    return out


def _audio_onset_chroma(y: np.ndarray, n_frames: int) -> np.ndarray:
    """Where a new note starts, by pitch class, pooled into the chroma frames (DLNCO-like:
    Ewert, Müller & Grosche 2009). The rise of each pitch class, not its level, so it pins the
    alignment to the attacks where plain chroma is blurred over a long window."""
    if len(y) < ONSET_FFT * 2:
        return np.zeros((n_frames, 12), np.float32)
    m = 1 + (len(y) - ONSET_FFT) // ONSET_HOP
    frames = np.lib.stride_tricks.as_strided(
        y, (m, ONSET_FFT), (y.strides[0] * ONSET_HOP, y.strides[0])
    )
    freqs = np.fft.rfftfreq(ONSET_FFT, 1 / SR)
    band = (freqs > 80) & (freqs < 4000)
    pc = np.round(69 + 12 * np.log2(freqs[band] / 440)).astype(int) % 12
    fold = np.zeros((int(band.sum()), 12), np.float32)
    fold[np.arange(len(pc)), pc] = 1
    window = np.hanning(ONSET_FFT).astype(np.float32)
    c = np.zeros((m, 12), np.float32)
    for a in range(0, m, 1024):
        mag = np.abs(np.fft.rfft(frames[a : a + 1024] * window, axis=1))[:, band]
        c[a : a + 1024] = np.log1p(100 * mag) @ fold
    rise = np.maximum(np.diff(c, axis=0, prepend=c[:1]), 0)
    # into chroma frames (centre of the onset window -> frame index)
    idx = ((np.arange(m) * ONSET_HOP + ONSET_FFT / 2) / SR / CHROMA_HOP).astype(int)
    out = np.zeros((n_frames, 12), np.float32)
    ok = idx < n_frames
    np.add.at(out, idx[ok], rise[ok])
    # keep only what stands out locally: the strength of a frame against the loudest around it
    strength = out.sum(axis=1)
    k = max(int(2.0 / CHROMA_HOP), 1)
    local = np.array([strength[max(0, i - k) : i + k + 1].max() for i in range(n_frames)]) + 1e-9
    rel = strength / local
    gate = np.where(rel > 0.15, rel, 0)
    out = _unit(out) * gate[:, None]
    return _decay(out)


def _score_onset_chroma(notes: list[tuple[float, float, int]], n_frames: int) -> np.ndarray:
    out = np.zeros((n_frames, 12), np.float32)
    for start, _, pitch in notes:
        a = min(int(start / CHROMA_HOP), n_frames - 1)
        for interval, weight in ((0, 1.0), (7, 0.35), (4, 0.15)):
            out[a, (pitch + interval) % 12] += weight
    out = _unit(out)
    return _decay(out)


def _onset_cost(s: np.ndarray, a: np.ndarray) -> np.ndarray:
    """Squared distance of unit-or-zero vectors, halved: 0 when both agree (also both empty),
    0.5 when only one side has an attack, 1 for attacks of unrelated pitch classes."""
    s, a = _unit(s).astype(np.float32), _unit(a).astype(np.float32)
    out = s @ a.T
    out *= -1.0
    out += 0.5 * (s * s).sum(axis=1)[:, None]
    out += 0.5 * (a * a).sum(axis=1)[None, :]
    return out


def _unit(c: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(c, axis=1, keepdims=True)
    return np.where(n > 1e-6, c / np.maximum(n, 1e-6), 0).astype(np.float32)


def _dtw(cost: np.ndarray, free_start: int) -> list[tuple[int, int]]:
    """DTW with steps that each advance the score, so a whole row is computed at once.

    Local tempo may run from a third to three times the written one; the audio may begin with
    `free_start` frames of silence and end with any amount (reverb)."""
    n_s, n_a = cost.shape
    inf = np.float32(1e9)
    total = np.full((n_s, n_a), inf, np.float32)
    back = np.zeros((n_s, n_a), np.int8)
    # skipping audio costs about what a poor match would, or the cheapest path would skip music
    total[0, :free_start] = cost[0, :free_start] + SKIP_FRAME * np.arange(free_start)
    for i in range(1, n_s):
        best = np.full(n_a, inf, np.float32)
        arg = np.zeros(n_a, np.int8)
        for k, (di, dj, w) in enumerate(DTW_STEPS):
            if i - di < 0:
                continue
            prev = np.full(n_a, inf, np.float32)
            prev[dj:] = total[i - di, : n_a - dj]
            cand = prev + w * cost[i]
            better = cand < best
            best[better] = cand[better]
            arg[better] = k
        total[i], back[i] = best, arg
    i, j = n_s - 1, int(np.argmin(total[-1] + SKIP_FRAME * np.arange(n_a)[::-1]))
    path = [(i, j)]
    while i > 0:
        di, dj, _ = DTW_STEPS[back[i, j]]
        i, j = i - di, j - dj
        if j < 0:
            break
        path.append((i, j))
    return path[::-1]


COARSE = 10  # two-pass DTW: frames per block of the coarse pass (0.5 s)
BAND = 8.0  # seconds either side of the coarse path searched by the fine pass (4 s lost two
# MAESTRO pieces: a coarse path that strays a few seconds in fast, dense passages)
BANDED_CELLS = 60_000_000  # full matrix above this many cells (~240 MB a float32 matrix)


def _blocks(c: np.ndarray, k: int) -> np.ndarray:
    """Sum of every `k` frames (the last block may be shorter)."""
    n = -(-len(c) // k)
    out = np.zeros((n, c.shape[1]), np.float32)
    np.add.at(out, np.arange(len(c)) // k, c)
    return out


def _row_cost(us, ua, silent_s, silent_a, os_, oa, i: int, lo: int, hi: int) -> np.ndarray:
    """One row of the chroma DTW cost (score frame `i` against audio frames lo..hi), the same
    sum as the full matrix: chroma distance, silence against silence free, onset chroma."""
    row = us[i] @ ua[lo:hi].T
    np.subtract(1.0, row, out=row)
    if silent_s[i]:
        row[silent_a[lo:hi]] = 0
    if os_ is not None:
        row *= 1 - ONSET_WEIGHT
        a = oa[lo:hi]
        on = -(a @ os_[i]) + 0.5 * float(os_[i] @ os_[i]) + 0.5 * (a * a).sum(axis=1)
        row += ONSET_WEIGHT * on
    return row.astype(np.float32)


def _dtw_banded(cost_row, n_s: int, n_a: int, lo: np.ndarray, width: int, free_start: int):
    """`_dtw` inside a band: row i only sees audio frames lo[i]..lo[i] + width, and each row's
    cost comes from `cost_row(i, lo, hi)`, so memory grows with the length, not its square."""
    inf = np.float32(1e9)
    total = np.full((n_s, width), inf, np.float32)
    back = np.zeros((n_s, width), np.int8)
    cols = np.arange(width)
    first = cost_row(0, lo[0], lo[0] + width)
    js = lo[0] + cols
    total[0, js < free_start] = (first + SKIP_FRAME * js)[js < free_start]
    for i in range(1, n_s):
        cost = cost_row(i, lo[i], lo[i] + width)
        js = lo[i] + cols
        best = np.full(width, inf, np.float32)
        arg = np.zeros(width, np.int8)
        for k, (di, dj, w) in enumerate(DTW_STEPS):
            if i - di < 0:
                continue
            src = js - dj - lo[i - di]
            ok = (src >= 0) & (src < width)
            prev = np.full(width, inf, np.float32)
            prev[ok] = total[i - di, src[ok]]
            cand = prev + w * cost
            better = cand < best
            best[better] = cand[better]
            arg[better] = k
        total[i], back[i] = best, arg
    js = lo[-1] + cols
    k = int(np.argmin(total[-1] + SKIP_FRAME * (n_a - 1 - js)))
    i, j = n_s - 1, int(js[k])
    path = [(i, j)]
    while i > 0:
        di, dj, _ = DTW_STEPS[back[i, j - lo[i]]]
        i, j = i - di, j - dj
        if j < 0 or not 0 <= j - lo[i] < width:
            break
        path.append((i, j))
    return path[::-1]


def _dtw_two_pass(us, ua, silent_s, silent_a, os_, oa, free_start: int):
    """The chroma DTW in two passes: a coarse one on blocks of `COARSE` frames, then the fine
    one only within `BAND` seconds of it. Memory and time grow with the length of the piece."""
    n_s, n_a = len(us), len(ua)
    cs, ca = _unit(_blocks(us, COARSE)), _unit(_blocks(ua, COARSE))
    coarse = 1.0 - cs @ ca.T
    coarse[
        np.ix_(
            _blocks(silent_s[:, None].astype(np.float32), COARSE)[:, 0] >= COARSE / 2,
            _blocks(silent_a[:, None].astype(np.float32), COARSE)[:, 0] >= COARSE / 2,
        )
    ] = 0
    rough = _dtw(coarse.astype(np.float32), free_start=max(free_start // COARSE, 1))
    ri = np.array([i for i, _ in rough], float) * COARSE + COARSE / 2
    rj = np.array([j for _, j in rough], float) * COARSE + COARSE / 2
    centre = np.interp(np.arange(n_s), ri, rj)
    half = round(BAND / CHROMA_HOP)
    width = min(2 * half + 1, n_a)
    lo = np.clip(np.rint(centre).astype(int) - half, 0, n_a - width)

    def cost_row(i: int, a: int, b: int) -> np.ndarray:
        return _row_cost(us, ua, silent_s, silent_a, os_, oa, i, a, b)

    return _dtw_banded(cost_row, n_s, n_a, lo, width, free_start)


def _running_median(x: np.ndarray, k: int) -> np.ndarray:
    if len(x) < k:
        return np.full_like(x, np.median(x)) if len(x) else x
    pad = k // 2
    padded = np.pad(x, pad, mode="edge")
    return np.median(np.lib.stride_tricks.sliding_window_view(padded, k), axis=1)


def chroma_path(
    score: Score,
    y: np.ndarray,
    onsets: Onsets,
    attacks: np.ndarray,
    *,
    quality: bool = False,
    two_pass: bool | None = None,
):
    """Audio time of every score attack (sorted score times), from pitch content and onsets.
    With `quality`, also the mean chroma similarity along the path (1 = identical pitch content,
    ~0.5 or less = the recording does not sound like this score)."""
    a_t, a_c = _audio_chroma(y)
    s_t, s_c = _score_chroma(score.notes, score.duration)
    if two_pass is None:  # long pieces: the full matrix would not fit a small server
        two_pass = len(s_t) * len(a_t) > BANDED_CELLS
    if two_pass:
        silent_s = np.linalg.norm(s_c, axis=1) < 1e-6
        level = np.linalg.norm(a_c, axis=1)
        silent_a = level < 1e-3 * max(float(level.max()), 1e-9)
        os_ = oa = None
        if ONSET_WEIGHT > 0:
            os_ = _unit(_score_onset_chroma(score.notes, len(s_t)))
            oa = _unit(_audio_onset_chroma(y, len(a_t)))
        path = _dtw_two_pass(
            _unit(s_c), _unit(a_c), silent_s, silent_a, os_, oa, free_start=int(5 / CHROMA_HOP)
        )
        return _finish_chroma(
            s_t, s_c, a_t, a_c, silent_s, silent_a, path, onsets, attacks, quality
        )
    cost = _unit(s_c).astype(np.float32) @ _unit(a_c).astype(np.float32).T
    np.subtract(1.0, cost, out=cost)  # float32 and in place: the matrix is the big allocation
    silent_s = np.linalg.norm(s_c, axis=1) < 1e-6
    level = np.linalg.norm(a_c, axis=1)
    silent_a = level < 1e-3 * max(float(level.max()), 1e-9)
    cost[np.ix_(silent_s, silent_a)] = 0  # silence matches silence
    if ONSET_WEIGHT > 0:
        on_s = _score_onset_chroma(score.notes, len(s_t))
        on_a = _audio_onset_chroma(y, len(a_t))
        cost *= 1 - ONSET_WEIGHT
        on = _onset_cost(on_s, on_a)
        on *= ONSET_WEIGHT
        cost += on
        del on
    path = _dtw(cost, free_start=int(5 / CHROMA_HOP))
    del cost
    return _finish_chroma(s_t, s_c, a_t, a_c, silent_s, silent_a, path, onsets, attacks, quality)


def _finish_chroma(s_t, s_c, a_t, a_c, silent_s, silent_a, path, onsets, attacks, quality):
    """From the DTW path to the audio time of every attack, refined on the onsets heard."""
    sounding = [(i, j) for i, j in path if not silent_s[i] and not silent_a[j]]
    us, ua = _unit(s_c), _unit(a_c)  # chroma alone, whatever the onsets weighed in the path
    similarity = float(np.mean([us[i] @ ua[j] for i, j in sounding])) if sounding else 0.0
    ps = s_t[[i for i, _ in path]]
    pa = a_t[[j for _, j in path]]
    at = np.interp(attacks, ps, pa)
    at = attacks + _running_median(at - attacks, SMOOTH)

    times = onsets.times
    for search, span in REFINE_ROUNDS:
        hit_s, hit_r = [], []
        for s, p in zip(attacks, at):
            lo, hi = np.searchsorted(times, [p - search, p + search])
            if hi > lo:
                near = times[lo:hi]
                hit_s.append(s)
                hit_r.append(near[np.argmin(np.abs(near - p))] - p)
        if not hit_s:
            break
        hs, hr = np.array(hit_s), np.array(hit_r)
        overall = float(np.median(hr))  # the chroma path's own lag, where nothing is heard
        corr = np.array(
            [
                np.median(hr[np.abs(hs - s) <= span]) if np.any(np.abs(hs - s) <= span) else overall
                for s in attacks
            ]
        )
        at = at + corr
    at = np.maximum.accumulate(at)  # never backwards; equal times are dropped as anchors
    return (at, similarity) if quality else at


@dataclass
class SyncResult:
    anchors: list[Anchor]
    matched: int
    total: int  # score attacks
    onsets: int
    max_drift: float  # largest gap between the audio and the written tempo (seconds)
    rate_spread: tuple[float, float]  # slowest and fastest local tempo ratio
    method: str = "onsets"  # "onsets", or "chroma" when too few attacks could be heard
    # for the report: what was matched to what
    attacks: list[tuple[float, int, int]] = field(default_factory=list)  # (score t, measure, note)
    path: list[tuple[int, float]] = field(default_factory=list)  # (attack index, audio time)
    onset_times: list[float] = field(default_factory=list)
    duration: float = 0.0  # seconds of audio


PITCH_REFINE = True  # chroma method: move unheard attacks to where their own pitches rise
PITCH_WINDOW = 0.3  # seconds either side of the chroma's time searched for that rise
PITCH_FFT, PITCH_HOP = 4096, 128
PITCH_SMOOTH = 4  # corrections are the median over this many attacks either side. Chroma
# forced on eval/, no refinement -> 0 neighbours -> 4: Bach10 median 87.5 -> 45.1 -> 59.2 ms,
# < 100 ms 54 -> 74 -> 65%; MAESTRO median of medians 45.9 -> 38.3 -> 40.2 ms, < 100 ms 71.9 ->
# 69.9 -> 74.3%. Four is better than none everywhere; alone, one attack's rise is noisy.


def _rise_time(y: np.ndarray, t: float, pitches: list[int]) -> float | None:
    """When the energy at the notes' own frequencies (fundamental and octave) rises fastest
    within `PITCH_WINDOW` of `t`; None when it does not rise."""
    a = int((t - PITCH_WINDOW) * SR) - PITCH_FFT // 2
    b = int((t + PITCH_WINDOW) * SR) + PITCH_FFT // 2
    if a < 0 or b > len(y) or not pitches:
        return None
    seg = y[a:b]
    n = 1 + (len(seg) - PITCH_FFT) // PITCH_HOP
    frames = np.lib.stride_tricks.as_strided(
        seg, (n, PITCH_FFT), (seg.strides[0] * PITCH_HOP, seg.strides[0])
    )
    mag = np.abs(np.fft.rfft(frames * np.hanning(PITCH_FFT).astype(np.float32), axis=1))
    freqs = np.fft.rfftfreq(PITCH_FFT, 1 / SR)
    bins = sorted(
        {
            int(np.argmin(np.abs(freqs - h * 440 * 2 ** ((p - 69) / 12))))
            for p in pitches
            for h in (1, 2)
        }
    )
    # linear magnitude: its steepest rise falls on the attack; on a log scale it came ~70 ms
    # early, as the window's edge first reached the note
    energy = mag[:, bins].sum(axis=1)
    rise = np.diff(energy)
    k = int(np.argmax(rise))
    if rise[k] <= 0:
        return None
    centre = (a + PITCH_FFT // 2 + (k + 0.5) * PITCH_HOP) / SR
    return float(centre)


def _refine_by_pitch(path: list[Match], score: Score, y: np.ndarray, onsets: Onsets) -> list[Match]:
    """Chroma times lag a soft attack under notes still sounding (Yule's harp: ~0.1 s). An
    attack that no onset confirms moves to where its own pitches rise, by the median correction
    of its neighbours, so one wrong rise cannot pull it away."""
    by_time: dict[float, list[int]] = defaultdict(list)
    for start, _, pitch in score.notes:
        by_time[round(start, 3)].append(pitch)
    heard = onsets.times
    corr = []
    for p in path:
        near = len(heard) and np.min(np.abs(heard - p.audio_t)) < 0.08
        r = None if near else _rise_time(y, p.audio_t, by_time.get(round(p.score_t, 3), []))
        corr.append(np.nan if r is None else r - p.audio_t)
    corr = np.array(corr)
    out = []
    for k, p in enumerate(path):
        if np.isnan(corr[k]):
            out.append(p)
            continue
        around = corr[max(k - PITCH_SMOOTH, 0) : k + PITCH_SMOOTH + 1]
        shift = float(np.nanmedian(around))
        out.append(Match(p.score_t, p.audio_t + shift, p.index))
    # keep the order: a move that would cross a neighbour is undone
    for k in range(1, len(out)):
        if out[k].audio_t <= out[k - 1].audio_t + MIN_GAP:
            out[k] = path[k] if path[k].audio_t > out[k - 1].audio_t + MIN_GAP else out[k]
    return [p for k, p in enumerate(out) if k == 0 or p.audio_t > out[k - 1].audio_t]


def suggest_anchors(
    score: Score,
    audio: str | Path | np.ndarray,
    *,
    tolerance: float = 0.03,
    rates: tuple[float, ...] | None = None,
    audio_duration: float | None = None,
    progress: Callable[[str, float], None] | None = None,
    pins: list[Anchor] | None = None,
) -> SyncResult:
    """Anchors that make the score follow the recording; see the module docstring.

    `progress(stage, fraction)` is called as the work goes on (fraction from 0 to 1).

    `pins`: anchors a person set (in the web editor, or by hand) where the sync went wrong. They
    come back unchanged, marked `pinned`, and the rest is fitted around them: the chroma guide is
    bent to go through them, the attacks are matched along that guide, and no automatic anchor
    lands across a pin. A few pins in the stretches the report flags fix the passages between."""
    step = progress or (lambda stage, fraction: None)
    step("decode", 0.0)
    y = decode_mono(audio) if not isinstance(audio, np.ndarray) else audio
    duration = audio_duration or len(y) / SR
    step("onsets", 0.1)
    raw = detect_onsets(y)
    onsets = drop_lead_in(raw)

    labelled: list[tuple[float, int, int]] = []  # (score time, measure, note)
    for m, times in enumerate(_attack_times(score), start=1):
        labelled += [(t, m, k) for k, t in enumerate(times, start=1)]
    labelled.sort()
    score_t = np.array([t for t, _, _ in labelled])
    pinned = _pins(pins, labelled, score.duration) if pins else None

    if rates is None:
        ratio = duration / max(score.duration, 1e-9)
        rates = tuple(sorted({1.0, round(ratio, 3), 0.8, 1.25}))
    audible = len(y) >= 0.3 * SR * score.duration and float(np.abs(y).max()) > 1e-4
    guide, similarity = None, 0.0
    step("chroma", 0.25)
    if score.notes and audible and len(score_t) >= 2:
        # chroma knows roughly where the music is; the onsets then say exactly when
        guide, similarity = chroma_path(score, y, onsets, score_t, quality=True)
        if similarity >= GUIDE_MIN_SIMILARITY:
            restored = restore_quiet_opening(raw, onsets, float(guide[0]))
            if restored is not onsets:  # refine the guide on the onsets given back
                onsets = restored
                guide, similarity = chroma_path(score, y, onsets, score_t, quality=True)
    reliable = guide is not None and similarity >= GUIDE_MIN_SIMILARITY
    if pinned is not None:
        # the person knows better than chroma where those notes are: bend the guide to them
        rate = duration / max(score.duration, 1e-9)
        guide = _pinned_guide(score_t, guide if reliable else None, pinned, rate)
        reliable = True
    # the last attack is left to `_final_chord`: matched with the rest, a long final
    # ritardando makes it cheaper to slip the whole piece by one attack than to wait for it
    body = score_t[:-1] if len(score_t) >= 3 else score_t
    step("match", 0.55)
    if pinned is not None:
        # the guide's usual tolerance even near the pins: making it exact there (0.03 s) was
        # worse on Chopin op. 10/12 (near 5 pins: median 104 -> 123 ms)
        path = match(body, onsets, rates=rates, guide=guide[: len(body)])
    else:
        path = match(body, onsets, rates=rates)
        if reliable and not _trusted(path, guide[: len(body)], len(body)):
            # the tempo alone got lost (rubato): follow the guide instead
            path = match(body, onsets, rates=rates, guide=guide[: len(body)])
    method = "onsets"
    if len(path) < MIN_COVER * len(score_t) and guide is not None:
        method = "chroma"
        path = [Match(float(s), float(a), k) for k, (s, a) in enumerate(zip(score_t, guide))]
        first_pinned = pinned is not None and 0 in pinned.index
        if not first_pinned and len(onsets.times) and path[0].audio_t < onsets.times[0] - FINAL_GAP:
            # the chroma path can start in the noise before the music: start on the first note
            first = float(onsets.times[0])
            path = [Match(path[0].score_t, first, 0)] + [p for p in path[1:] if p.audio_t > first]
        if PITCH_REFINE:
            path = _refine_by_pitch(path, score, y, onsets)
        near = [np.min(np.abs(onsets.times - p.audio_t)) for p in path] if len(onsets.times) else []
        matched = int(sum(d < 0.08 for d in near))
    if len(path) < 2:
        raise ValueError("could not match the audio to the score (too few onsets found)")
    step("finish", 0.9)
    if pinned is None or len(score_t) - 1 not in pinned.index:
        path = _final_chord(path, score_t, onsets, y)
    if pinned is not None:
        path = _apply_pins(path, score_t, pinned)
        if pinned.end is not None:
            path = [p for p in path if p.audio_t < pinned.end - PIN_GAP or p.index in pinned.index]
    if method == "onsets":
        matched = len(path)

    if pinned is None:
        kept = _increasing(_simplify(path, tolerance))
    else:
        kept = _simplify_pinned(path, set(pinned.index), tolerance)
    anchors = [
        Anchor(
            p.audio_t,
            labelled[p.index][1],
            labelled[p.index][2],
            pinned=pinned is not None and p.index in pinned.index,
        )
        for p in kept
    ]
    if pinned is not None and pinned.end is not None:
        anchors.append(Anchor(pinned.end, pinned=True))
    s = np.array([p.score_t for p in path])
    a = np.array([p.audio_t for p in path])
    drift = np.abs((a - a[0]) - (s - s[0]))
    local = np.diff(a) / np.maximum(np.diff(s), 1e-9)
    step("done", 1.0)
    return SyncResult(
        anchors=anchors,
        matched=matched,
        total=len(labelled),
        onsets=len(onsets.times),
        max_drift=float(drift.max()),
        rate_spread=(float(np.percentile(local, 5)), float(np.percentile(local, 95))),
        method=method,
        attacks=list(labelled),
        path=[(p.index, p.audio_t) for p in path],
        onset_times=[float(t) for t in onsets.times],
        duration=float(duration),
    )
