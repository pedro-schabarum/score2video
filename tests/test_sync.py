import json

import pytest

from score2video.score import load_score
from score2video.sync import Anchor, TimeWarp, build_warp, interp, load_anchors

from .conftest import EXAMPLE


def test_interp_inside_and_outside_range():
    xs, ys = [0.0, 10.0], [0.0, 20.0]
    assert interp(5, xs, ys) == 10
    assert interp(-1, xs, ys) == -2  # extends the first segment
    assert interp(12, xs, ys) == 24  # extends the last segment


def test_warp_requires_increasing_anchors():
    with pytest.raises(ValueError):
        TimeWarp([0.0, 5.0, 4.0], [0.0, 5.0, 9.0])


def test_default_warp_is_identity_plus_offset():
    score = load_score(EXAMPLE)
    warp = build_warp(score, offset=1.5)
    assert warp.to_score(1.5) == pytest.approx(0.0)
    assert warp.to_score(1.5 + score.duration) == pytest.approx(score.duration)


def test_fit_stretches_score_to_audio():
    score = load_score(EXAMPLE)
    warp = build_warp(score, audio_duration=score.duration * 2, fit=True)
    assert warp.to_score(score.duration) == pytest.approx(score.duration / 2)


def test_anchors_pin_measures_to_audio_times(tmp_path):
    score = load_score(EXAMPLE)  # 16 measures of 2.4 s at the written tempo
    path = tmp_path / "anchors.json"
    path.write_text(json.dumps([{"measure": 1, "time": 0.5}, {"measure": 9, "time": 30.0}]))
    warp = build_warp(score, anchors=load_anchors(path))
    assert warp.to_score(0.5) == pytest.approx(0.0)
    assert warp.to_score(30.0) == pytest.approx(8 * 2.4)  # start of measure 9
    assert warp.to_score(15.25) == pytest.approx(4 * 2.4)  # halfway between the two anchors


def test_anchor_out_of_range_is_an_error():
    score = load_score(EXAMPLE)
    with pytest.raises(ValueError):
        build_warp(score, anchors=[Anchor(10.0, 99)])


def test_anchors_can_pin_single_notes_inside_a_measure(tmp_path):
    score = load_score(EXAMPLE)  # quarter notes every 0.6 s, 4 per measure
    path = tmp_path / "anchors.json"
    path.write_text(
        json.dumps(
            [
                {"measure": 1, "time": 0.0},
                {
                    "measure": 2,
                    "note": 3,
                    "time": 6.0,
                },  # 3rd quarter of measure 2 (written at 3.6 s)
                {"end": 38.4},
            ]
        )
    )
    warp = build_warp(score, anchors=load_anchors(path))
    assert warp.to_score(6.0) == pytest.approx(2.4 + 2 * 0.6)
    assert warp.to_score(3.0) == pytest.approx((2.4 + 1.2) / 2)  # halfway between anchors


def test_anchor_note_out_of_range_is_an_error():
    score = load_score(EXAMPLE)
    with pytest.raises(ValueError, match="note"):
        build_warp(score, anchors=[Anchor(1.0, 1, 9)])
