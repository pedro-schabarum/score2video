"""The vectorised matching must give what the plain loop gave: the same path, the same cost.

The loop did part of its sums in float32 when the onsets came as float32 (`np.float32 + 7.0`
stays float32), depending on the path; the vectorised one stays in float64. With float32 input
the costs then differ in the 8th digit or so, and the path stays the same."""

import numpy as np
import pytest

from score2video.autosync import Onsets, _viterbi

from .viterbi_reference import viterbi as reference


def _case(
    seed, n=120, rubato=0.3, guided=False, dtype=np.float64, sdtype=None, missing=0.08, extra=0.15
):
    rng = np.random.default_rng(seed)
    durs = rng.choice([0.125, 0.25, 0.5, 0.5, 1.0, 1.5], size=n)
    score_t = np.concatenate([[0.0], np.cumsum(durs)[:-1]])
    local = np.clip(np.exp(np.cumsum(rng.normal(0, rubato * 0.08, n))), 0.5, 2.0)
    gaps = durs * local
    ferm = rng.random(n) < 0.03  # fermatas: the hold branch
    gaps[ferm] += rng.uniform(0.5, 2.5, ferm.sum())
    audio = 1.5 + np.concatenate([[0.0], np.cumsum(gaps)[:-1]]) + rng.normal(0, 0.012, n)
    heard = audio[rng.random(n) > missing]
    noise = rng.uniform(0.5, audio[-1] + 2, int(extra * n))
    times = np.sort(np.concatenate([heard, noise])).astype(dtype)
    strength = rng.uniform(0.2, 1.0, len(times)).astype(sdtype or dtype)
    # equal strengths make equal costs: the tie-breaking order is tested too
    strength[::7] = strength[0]
    guide = None
    if guided:
        guide = np.maximum.accumulate(audio + rng.normal(0, 0.15, n).cumsum() * 0.02)
    return score_t, Onsets(times, strength), guide


CASES = [
    {"seed": 1},
    {"seed": 2, "rubato": 0.7},
    {"seed": 3, "guided": True},
    {"seed": 4, "guided": True, "rubato": 0.7},
    {"seed": 5, "dtype": np.float32},
    {"seed": 6, "dtype": np.float32, "guided": True},
    {"seed": 10, "sdtype": np.float32},  # as `detect_onsets` gives them
    {"seed": 11, "sdtype": np.float32, "guided": True, "rubato": 0.7},
    {"seed": 7, "missing": 0.4, "extra": 0.6},  # long runs of unheard notes, much noise
    {"seed": 8, "n": 12},
    {"seed": 9, "n": 3, "guided": True},
]


@pytest.mark.parametrize("kw", CASES)
@pytest.mark.parametrize("rate", [0.8, 1.0, 1.25])
def test_same_path_and_cost_as_the_plain_loop(kw, rate):
    score_t, onsets, guide = _case(**kw)
    cost, path = _viterbi(score_t, onsets, rate, 5.0, guide)
    ref_cost, ref_path = reference(score_t, onsets, rate, 5.0, guide)
    assert path == ref_path
    if ref_cost == float("inf"):
        assert cost == ref_cost
    else:
        exact = onsets.times.dtype == onsets.strength.dtype == np.float64
        assert cost == pytest.approx(ref_cost, rel=1e-12 if exact else 1e-6)


def test_a_guide_far_from_every_onset_gives_no_path_in_both():
    score_t = np.arange(0.0, 6.0, 0.5)
    onsets = Onsets(np.arange(1.0, 7.0, 0.5), np.full(12, 0.8))
    guide = score_t + 40.0  # nothing within GUIDE_WIN
    assert _viterbi(score_t, onsets, 1.0, 5.0, guide) == reference(score_t, onsets, 1.0, 5.0, guide)
