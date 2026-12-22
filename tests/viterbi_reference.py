"""The matching loop as it was before vectorising it (0.5.0), kept to prove the fast one
gives the same result: same path, same cost, same tie-breaking."""

from __future__ import annotations

import numpy as np

from score2video import autosync
from score2video.autosync import (
    BEAM,
    GUIDE_FREE,
    GUIDE_SIGMA,
    GUIDE_WIN,
    HOLD_COST,
    MAX_HOLD,
    MAX_SKIP,
    RESYNC_COST,
    SIGMA,
    SKIP_COST,
    WINDOW,
    Match,
    Onsets,
)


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


START_SKIP_COST = autosync.START_SKIP_COST


def viterbi(
    score_t: np.ndarray,
    onsets: Onsets,
    rate0: float,
    lead: float,
    guide: np.ndarray | None = None,
) -> tuple[float, list[Match]]:
    """With a `guide` (rough audio time of every attack, from chroma) the search stays near it
    and may drop the tempo prediction to pick up again where the guide says: that is what lets
    it survive rubato, where the next attack can come earlier or later than any smooth tempo."""
    n, times = len(score_t), onsets.times
    # states[i]: {onset j: (cost, previous (i, j) or None, rate)}
    states: list[dict[int, tuple[float, tuple[int, int] | None, float]]] = [{} for _ in range(n)]
    first = float(times[0]) if len(times) else 0.0
    for i in range(min(MAX_SKIP + 1, n)):
        if guide is None:
            js = np.where(times < first + lead + score_t[i] * rate0 + 1.0)[0]
        else:
            js = range(*_band(times, guide, i))
        for j in js:
            cost = i * START_SKIP_COST - 0.5 * onsets.strength[j]
            if guide is None:
                cost += 0.5 * (times[j] - first) / SIGMA * 0.1
            else:
                cost += _guide_cost(times[j], guide, i)
            states[i][int(j)] = (cost, None, rate0)
    states[0] = _prune(states[0])

    for i in range(1, n):
        g_lo, g_hi = _band(times, guide, i)
        for back in range(1, MAX_SKIP + 2):
            p = i - back
            if p < 0:
                break
            ds = score_t[i] - score_t[p]
            for jp, (cost_p, _, rate) in states[p].items():
                pred = times[jp] + ds * rate
                lo, hi = np.searchsorted(times, [pred - WINDOW, pred + WINDOW])
                for j in range(max(lo, jp + 1, g_lo), min(hi, g_hi)):
                    dev = abs(times[j] - pred) / SIGMA + _guide_cost(times[j], guide, i)
                    cost = cost_p + dev + (back - 1) * SKIP_COST - 0.5 * onsets.strength[j]
                    cur = states[i].get(j)
                    if cur is None or cost < cur[0]:
                        observed = (times[j] - times[jp]) / ds
                        weight = ds / (ds + 0.6)
                        new_rate = float(np.clip(rate + weight * (observed - rate), 0.4, 2.5))
                        states[i][j] = (cost, (p, jp), new_rate)
                if back == 1:  # held: the next attack is later than any tempo could explain
                    end = min(int(np.searchsorted(times, pred + MAX_HOLD)), g_hi)
                    for j in range(max(hi, jp + 1, g_lo), end):
                        cost = cost_p + HOLD_COST - 0.5 * onsets.strength[j]
                        cost += _guide_cost(times[j], guide, i)
                        cur = states[i].get(j)
                        if cur is None or cost < cur[0]:
                            states[i][j] = (cost, (p, jp), rate)  # the tempo is not changed by it
            if guide is not None and back == 1 and states[p]:
                # resync from the cheapest state: any onset near the guide, tempo from the guide
                jp, (cost_p, _, rate) = min(states[p].items(), key=lambda kv: kv[1][0])
                ds = max(score_t[i] - score_t[p], 1e-3)
                g_rate = float(np.clip((guide[i] - guide[p]) / ds, 0.4, 2.5))
                for j in range(max(g_lo, jp + 1), g_hi):
                    cost = cost_p + RESYNC_COST + _guide_cost(times[j], guide, i)
                    cost -= 0.5 * onsets.strength[j]
                    cur = states[i].get(j)
                    if cur is None or cost < cur[0]:
                        states[i][j] = (cost, (p, jp), g_rate)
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
