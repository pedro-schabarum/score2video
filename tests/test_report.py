import numpy as np
import pytest

from score2video.autosync import suggest_anchors
from score2video.report import analyse, render_report
from score2video.score import load_score
from score2video.sync import _attack_times

from .conftest import EXAMPLE
from .test_autosync import _tones


@pytest.fixture(scope="module")
def score():
    return load_score(EXAMPLE)


def _labelled(score):
    return [(t, m) for m, times in enumerate(_attack_times(score), start=1) for t in times]


def test_a_run_of_notes_not_heard_is_a_stretch_to_check(score):
    # what the matching leaves out is placed by the tempo: a long run of it may drift
    from score2video.autosync import SyncResult
    from score2video.sync import Anchor

    labelled = [
        (t, m, k) for m, ts in enumerate(_attack_times(score), 1) for k, t in enumerate(ts, 1)
    ]
    times = [0.5 + 1.1 * t for t, _, _ in labelled]
    path = [(i, a) for i, a in enumerate(times) if not 20 <= i < 30]
    result = SyncResult(
        anchors=[Anchor(times[0], 1, 1), Anchor(times[-1], labelled[-1][1], labelled[-1][2])],
        matched=len(path),
        total=len(labelled),
        onsets=len(path),
        median_offset=0.5,
        max_drift=0.0,
        rate_spread=(1.1, 1.1),
        attacks=labelled,
        path=path,
        onset_times=[a for _, a in path],
        duration=times[-1] + 2,
    )
    data, stretches = analyse(score, result)
    assert not data["heard"][20:30].any() and data["heard"][:20].all()
    assert len(stretches) == 1 and stretches[0].kind == "unheard"
    assert stretches[0].first == labelled[20][1:] and stretches[0].last == labelled[29][1:]
    assert abs(stretches[0].start - times[20]) < 0.01


def test_a_slip_in_the_matching_is_pointed_at(score):
    # four notes the recording lacks: more than the matching may skip, so it slips by one
    # attack from there; the report must send the reader to where that starts
    attacks = np.array([t for t, _ in _labelled(score)])
    times = 0.5 + 1.1 * attacks
    keep = np.ones(len(times), bool)
    keep[20:24] = False
    result = suggest_anchors(score, _tones(times[keep], times[-1] + 2))
    _, stretches = analyse(score, result)
    assert any(s.start - 1.0 <= times[20] <= s.end + 1.0 for s in stretches)


def test_a_held_note_is_listed_as_slower_than_usual(score):
    attacks = np.array([t for t, _ in _labelled(score)])
    times = 0.5 + 1.1 * attacks
    times[40:] += 3.0  # a fermata before attack 40
    result = suggest_anchors(score, _tones(times, times[-1] + 2))
    _, stretches = analyse(score, result)
    slow = [s for s in stretches if s.kind == "tempo"]
    assert len(slow) == 1
    assert "slower" in slow[0].detail
    assert slow[0].start <= times[39] + 0.05 and slow[0].end >= times[40] - 0.05


def test_a_clean_sync_has_nothing_to_check(score):
    attacks = np.array([t for t, _ in _labelled(score)])
    result = suggest_anchors(score, _tones(0.5 + 1.1 * attacks, 1.1 * attacks[-1] + 3))
    data, stretches = analyse(score, result)
    assert data["heard"].all()
    assert stretches == []
    page = render_report(score, result, title="scale")
    assert "<svg" in page and "Nothing stands out" in page
    assert f"{len(attacks)}/{len(attacks)}</b> attacks heard" in page
