import json
from dataclasses import fields

import numpy as np
import pytest

from score2video import api
from score2video.cli import build_parser
from score2video.sync import _attack_times

from .conftest import EXAMPLE
from .test_autosync import _tones


@pytest.fixture(scope="module")
def score():
    return api.load_score(EXAMPLE)


@pytest.fixture(scope="module")
def synced(score):
    attacks = np.array([t for ts in _attack_times(score) for t in ts])
    times = 0.5 + 1.1 * attacks
    seen = []
    result = api.sync(
        score, _tones(times, times[-1] + 2), progress=lambda s, f: seen.append((s, f))
    )
    return result, seen


def test_info_describes_the_score():
    meta = api.info(EXAMPLE)
    assert meta.pages >= 1 and meta.measures > 0 and meta.duration > 0
    assert meta.timemap_warning is None


def test_sync_reports_its_progress(synced):
    _, seen = synced
    stages = [s for s, _ in seen]
    fractions = [f for _, f in seen]
    assert stages[0] == "decode" and stages[-1] == "done"
    assert fractions == sorted(fractions) and fractions[-1] == 1.0


def test_report_data_is_json_and_draws_the_same_page(score, synced):
    from score2video.report import render_report

    result, _ = synced
    data = api.report_data(score, result)
    again = json.loads(json.dumps(data))  # plain JSON all the way down
    assert again == data
    assert len(data["attacks"]) == result.total
    assert len(data["measures"]) == len(score.measure_ids)
    assert data["anchors"][0]["time"] == pytest.approx(result.anchors[0].time)
    assert api.render_report_html(again, title="x") == render_report(score, result, title="x")


def test_element_ids_are_the_same_in_every_load(score):
    other = api.load_score(EXAMPLE)
    assert [e.on for e in score.events] == [e.on for e in other.events]
    assert score.measure_ids == other.measure_ids


def test_note_times_follow_the_anchors(score):
    written = api.note_times(score)
    end = api.Anchor(1.0 + 2 * score.duration)
    slow = api.note_times(score, [api.Anchor(1.0, 1, 1), end])
    first = score.events[0].on[0]
    last = score.events[-1].on[0]
    assert written[first] == pytest.approx(0.0) and slow[first] == pytest.approx(1.0)
    assert slow[last] - slow[first] == pytest.approx(2 * (written[last] - written[first]))
    assert all(m in slow for m in score.measure_ids)
    assert first in score.pages[0]  # the ids are the ones drawn on the page


def _warp(x, xs, ys):  # what a page does with score_map: the core's interpolation, rewritten
    if len(xs) == 1:
        return ys[0] + x - xs[0]
    i = min(max(int(np.searchsorted(xs, x, side="right")) - 1, 0), len(xs) - 2)
    return ys[i] + (x - xs[i]) * (ys[i + 1] - ys[i]) / (xs[i + 1] - xs[i])


def test_score_map_redoes_note_times(score):
    m = api.score_map(score)
    assert json.loads(json.dumps(m)) == m
    assert len(m["attacks"]) == len(score.measure_ids) == len(m["measure_ids"])
    anchors = [api.Anchor(0.7, 1, 1), api.Anchor(4.0, 3, 2), api.Anchor(9.5, 9, 1)]
    anchors.append(api.Anchor(30.0))  # the end
    pairs = sorted(
        (m["duration"] if a.measure is None else m["attacks"][a.measure - 1][a.note - 1], a.time)
        for a in anchors
    )
    xs, ys = [p[0] for p in pairs], [p[1] for p in pairs]
    expected = api.note_times(score, anchors)
    assert set(m["elements"]) == set(expected)
    for el, t in m["elements"].items():
        assert _warp(t, xs, ys) == pytest.approx(expected[el], abs=1e-9)
    # A single anchor only shifts.
    one = api.note_times(score, [api.Anchor(2.0, 2, 1)])
    x0 = m["attacks"][1][0]
    assert all(_warp(t, [x0], [2.0]) == pytest.approx(one[e]) for e, t in m["elements"].items())


def test_score_map_says_which_attack_a_note_is(score):
    m = api.score_map(score)
    for measure, times in enumerate(m["attacks"], 1):
        for note, t in enumerate(times, 1):
            ids = [e for e, at in m["attack_of"].items() if at == [measure, note]]
            assert ids and all(m["elements"][e] == t for e in ids)
            assert all(e in score.pages[0] or any(e in p for p in score.pages) for e in ids)
    assert not set(m["attack_of"]) & set(score.rest_times)  # rests are not anchor targets


def test_anchors_read_from_plain_data(score):
    items = [{"measure": 1, "time": 0.5}, {"measure": 2, "note": 2, "time": 2.0}, {"end": 9.0}]
    anchors = api.anchors_from_json(items)
    assert anchors[1] == api.Anchor(2.0, 2, 2) and anchors[2].measure is None
    assert api.anchors_to_json(anchors)[1] == {"measure": 2, "note": 2, "time": 2.0}
    api.validate_anchors(score, anchors)
    for bad in ([{"time": 1}], [{"measure": "x", "time": 1}], [{"end": -1}], {"end": 1}):
        with pytest.raises(ValueError):
            api.anchors_from_json(bad)


def test_anchors_that_go_backwards_or_out_of_range_are_rejected(score):
    with pytest.raises(ValueError, match="increasing"):
        api.validate_anchors(score, [api.Anchor(5.0, 1, 1), api.Anchor(2.0, 2, 1)])
    with pytest.raises(ValueError, match="out of range"):
        api.validate_anchors(score, [api.Anchor(1.0, 999, 1)])
    with pytest.raises(ValueError):
        api.validate_anchors(score, [])


def test_render_options_come_from_plain_data():
    opts = api.RenderOptions.from_dict({"size": [1080, 1920], "style": "cinematic"})
    assert opts.size == (1080, 1920)
    assert api.RenderOptions.from_dict(opts.to_dict()) == opts
    with pytest.raises(ValueError, match="unknown"):
        api.RenderOptions.from_dict({"colour": "red"})
    with pytest.raises(ValueError, match="stack"):
        api.RenderOptions.from_dict({"layout": "stack"})
    with pytest.raises(ValueError):
        api.RenderOptions.from_dict({"layout": "spiral"})


def test_render_options_cover_every_render_flag():
    # a web form built on RenderOptions offers what the command line does
    parser = build_parser()
    render = next(
        a for a in parser._subparsers._group_actions[0].choices.items() if a[0] == "render"
    )[1]
    flags = {a.dest for a in render._actions} - {"help", "score", "audio", "output", "preview"}
    flags = {"credits" if f == "credit" else f for f in flags - {"anchors"}}
    assert flags == {f.name for f in fields(api.RenderOptions)}


SMALL = {"size": [320, 180], "fps": 10, "jobs": 1, "tail": 0.0}


def test_render_reports_progress_and_writes_the_video(tmp_path):
    seen = []
    out = tmp_path / "v.mp4"
    done = api.render(
        EXAMPLE,
        out,
        options=api.RenderOptions.from_dict({**SMALL, "end": 1.5}),
        progress=lambda s, f: seen.append((s, f)),
    )
    assert out.exists() and done.frames == 15
    frames = [f for s, f in seen if s == "frames"]
    assert frames[0] == 0.0 and frames == sorted(frames) and seen[-1] == ("done", 1.0)


@pytest.mark.parametrize("jobs", [1, 2])
def test_cancelled_render_leaves_no_file(tmp_path, jobs):
    out = tmp_path / "v.mp4"
    calls = []

    def cancel():
        calls.append(1)
        return len(calls) > 3

    with pytest.raises(api.Cancelled):
        opts = api.RenderOptions.from_dict({**SMALL, "jobs": jobs})
        api.render(EXAMPLE, out, options=opts, cancel=cancel)
    assert not out.exists()


def test_preview_writes_one_frame(tmp_path):
    out = api.preview(EXAMPLE, tmp_path / "p.png", 1.0, options=api.RenderOptions(size=(320, 180)))
    assert out.exists()


def test_pins_come_back_as_they_are(score, synced):
    result, _ = synced
    # move one anchor by 0.3 s and pin it: the sync keeps it and nothing crosses it
    a = result.anchors[len(result.anchors) // 2]
    pin = api.Anchor(a.time + 0.3, a.measure, a.note, pinned=True)
    attacks = np.array([t for ts in _attack_times(score) for t in ts])
    times = 0.5 + 1.1 * attacks
    again = api.sync(score, _tones(times, times[-1] + 2), pins=[pin])
    kept = [b for b in again.anchors if b.pinned]
    assert [(b.measure, b.note) for b in kept] == [(pin.measure, pin.note)]
    assert kept[0].time == pytest.approx(pin.time, abs=0.001)  # to the millisecond
    t = [b.time for b in again.anchors]
    assert t == sorted(t) and len(set(t)) == len(t)
    api.validate_anchors(score, again.anchors)
    assert api.anchors_to_json([pin])[0]["pin"] is True
    back = api.anchors_from_json(api.anchors_to_json([pin]))
    assert back == [api.Anchor(round(pin.time, 3), pin.measure, pin.note, pinned=True)]
    with pytest.raises(ValueError):
        api.sync(score, _tones(times, 5), pins=[api.Anchor(1.0, 99, 1, pinned=True)])
