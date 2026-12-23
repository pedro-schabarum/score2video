import json

import pytest

from score2video.score import Event, Score, load_score, timemap_warning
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


def _score_with_measure_starts(starts: list[float]) -> Score:
    events = [Event(t=t, on=(f"n{i}",), measure_id=f"m{i}") for i, t in enumerate(starts)]
    return Score(pages=[], events=events, measure_ids=[e.measure_id for e in events], duration=9.0)


def test_timemap_warning_quiet_for_a_sound_score():
    assert timemap_warning(load_score(EXAMPLE)) is None
    assert timemap_warning(_score_with_measure_starts([0.0, 2.0, 4.0])) is None


def test_timemap_warning_names_the_measures_that_go_back():
    # like Chopin's Barcarolle in Verovio: measure 2 starts 26 s before measure 1
    warning = timemap_warning(_score_with_measure_starts([30.0, 4.0, 33.0, 8.0, 8.0]))
    assert warning is not None
    assert "3 measure(s)" in warning
    assert "m. 2 at 4.00 s after 30.00 s" in warning
    assert "m. 5" in warning  # a measure that does not move forward counts too


def test_info_prints_the_timemap_warning(monkeypatch, capsys):
    from score2video import api, cli

    broken = _score_with_measure_starts([30.0, 4.0])
    monkeypatch.setattr(api, "load_score", lambda *a, **k: broken)
    assert cli.main(["info", "whatever.musicxml"]) == 0
    assert "warning: the score's timemap goes backwards" in capsys.readouterr().err
