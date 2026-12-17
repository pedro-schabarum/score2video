import numpy as np
import pytest

from score2video.cinematic import CinematicRenderer
from score2video.cli import main
from score2video.frames import FrameRenderer
from score2video.score import load_score
from score2video.viewport import SLIDE_TIME, Viewport

from .conftest import EXAMPLE

# a steady piece: one note every half second, 100 px apart, on a strip that ends just after it
KEY_T = np.arange(0, 20, 0.5)
KEY_X = 200 + KEY_T * 200
VIEW = 1000


def _path(mode, **kw):
    v = Viewport(KEY_T, KEY_X, strip_width=4300, view_width=VIEW, mode=mode, **kw)
    ts = np.arange(-1, 21, 1 / 30)
    return v, ts, np.array([v.at(t) for t in ts])


def test_scroll_starts_still_moves_forward_smoothly_and_stops_at_the_end():
    v, ts, left = _path("scroll")
    assert left[0] == 0 and left[-1] == v.limit
    assert (np.diff(left) >= 0).all()
    assert np.abs(np.diff(left, 2)).max() <= 3  # no jolts: speed changes gently
    mid = (ts > 6) & (ts < 14)  # steady part: the music is read at a fixed point
    reading = np.interp(ts[mid], KEY_T, KEY_X) - left[mid]
    assert np.ptp(reading) < 15 and abs(reading.mean() - v.read_at) < 15


def test_slide_holds_still_and_moves_only_in_short_slides():
    _, ts, left = _path("slide")
    moving = np.diff(left) != 0
    runs = np.diff(np.flatnonzero(np.diff(np.r_[0, moving.astype(int), 0])))[::2]
    assert len(runs) >= 3 and runs.max() / 30 <= SLIDE_TIME + 0.1
    cursor = np.interp(ts, KEY_T, KEY_X) - left
    on_screen = (ts >= 0) & (ts <= KEY_T[-1])
    assert cursor[on_screen].max() < VIEW  # the music never runs off the right edge


def test_lead_keeps_the_music_clear_of_the_fixed_clef():
    _, ts, left = _path("slide", lead=300)
    cursor = np.interp(ts, KEY_T, KEY_X) - left
    assert cursor[(ts > 3) & (ts < 19)].min() > 300


def test_unknown_mode_is_an_error():
    with pytest.raises(ValueError):
        Viewport(KEY_T, KEY_X, strip_width=5000, view_width=VIEW, mode="spin")


@pytest.fixture(scope="module")
def strip():
    return load_score(EXAMPLE, width=960, height=540, scale=55, strip=True)


def test_strip_is_one_page_wider_than_the_video(strip):
    assert len(strip.pages) == 1
    width = float(strip.pages[0].split('width="')[1].split("px")[0])
    assert width > 960


@pytest.mark.parametrize("mode", ["scroll", "slide"])
def test_cinematic_scrolling_frames_keep_the_clef_once_the_strip_has_moved(strip, mode):
    r = CinematicRenderer(strip, size=(960, 540), scroll=mode)
    assert r._header is not None
    late = r.screens[0].key_t[-1] - 0.5
    assert r.viewport.at(late) > 0
    im = np.asarray(r.frame(late).convert("L"), np.float32)
    s = r.screens[0]
    hw = r._header.shape[1]
    # clef and key signature drawn at the left edge of the band
    assert im[s.y0 : s.y1, 5:hw].max() > 120


@pytest.mark.parametrize("mode", ["scroll", "slide"])
def test_plain_scrolling_frames_have_the_video_size(strip, mode):
    r = FrameRenderer(strip, size=(960, 540), scroll=mode)
    assert r.frame(r.timeline.keys[-1].t).size == (960, 540)


def test_cli_layout_scroll_preview(tmp_path):
    out = tmp_path / "s.png"
    args = ["render", str(EXAMPLE), "--size", "640x360", "--layout", "scroll", "-o", str(out)]
    assert main([*args, "--preview", "3"]) == 0 and out.exists()
    assert main([*args, "--style", "cinematic", "--preview", "3"]) == 0


def test_cli_scroll_and_auto_layout_do_not_mix():
    assert main(["render", str(EXAMPLE), "--layout", "slide", "--auto-layout"]) == 1


def test_ahead_shows_coming_notes_dimmed_and_only_a_little_ahead(strip):
    def extra_ink(dt):
        """How much brighter the score is, around the note `dt` seconds ahead, with --ahead 2."""
        layers = []
        for ahead in (0.0, 2.0):
            r = CinematicRenderer(strip, size=(960, 540), scroll="scroll", ahead=ahead, glow=0)
            s = r.screens[0]
            t = float(s.key_t[8])
            x = int(np.interp(t + dt, s.key_t, s.key_x)) - r.viewport.at(t)
            band = r._screen_on(np.zeros_like(r._bg_np), 0, t)[s.y0 : s.y1, x - 6 : x + 14]
            layers.append(band.astype(np.float32))
        return (layers[1] - layers[0]).max()

    assert extra_ink(1.0) > 30  # within the look-ahead: drawn, dimmed
    assert extra_ink(1.0) < 120  # ... but well below a note that has sounded
    assert extra_ink(4.0) < 3  # beyond it: not drawn yet


@pytest.fixture(scope="module")
def stacked():
    score = load_score(EXAMPLE, width=540, height=960, scale=50, systems_per_page=1)
    return CinematicRenderer(score, size=(540, 960), scroll="stack", glow=0)


def test_stack_needs_several_systems_and_draws_them_one_under_another(stacked):
    assert len(stacked.screens) >= 3
    tops = stacked._tops
    assert (np.diff(tops) > 0).all()  # each system starts below the one before
    t = float(stacked.screens[0].key_t[1])
    im = np.asarray(stacked.frame(t, audio_time=t).convert("L"), np.float32)
    h = 960
    rows_with_ink = (im[int(0.2 * h) : int(0.84 * h)] > 90).any(axis=1)
    # staves of more than one system are on screen at once
    runs = np.flatnonzero(np.diff(np.r_[0, rows_with_ink.astype(int), 0]))
    assert len(runs) // 2 >= 2


def test_stack_moves_up_when_the_music_reaches_the_next_system(stacked):
    first_of_second = float(stacked.screens[1].first_t)
    before = stacked._which_screens(first_of_second - 1.0, first_of_second - 1.0)
    after = stacked._which_screens(first_of_second + 1.0, first_of_second + 1.0)
    assert before[0] == 0 and after[0] == 1


def test_stack_needs_the_cinematic_style():
    assert main(["render", str(EXAMPLE), "--layout", "stack", "--preview", "1"]) == 1


def test_cli_vertical_stack_preview(tmp_path):
    out = tmp_path / "v.png"
    args = ["render", str(EXAMPLE), "--style", "cinematic", "--layout", "stack"]
    assert main([*args, "--size", "360x640", "--preview", "2", "-o", str(out)]) == 0
    from PIL import Image

    assert Image.open(out).size == (360, 640)
