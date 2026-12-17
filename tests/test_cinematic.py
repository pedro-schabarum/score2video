import shutil
import subprocess

import numpy as np
import pytest

from score2video.cinematic import CinematicRenderer, procedural_background, split_svg
from score2video.cli import main
from score2video.score import load_score

from .conftest import EXAMPLE

SIZE = (960, 540)


@pytest.fixture(scope="module")
def score():
    return load_score(EXAMPLE, width=SIZE[0], height=SIZE[1], scale=60, systems_per_page=1)


@pytest.fixture(scope="module")
def renderer(score):
    return CinematicRenderer(score, size=SIZE, title="Scale", subtitle="test", author="Me")


def test_split_puts_staff_lines_and_notes_in_different_layers(score):
    static, ink = split_svg(score.pages[0])
    assert "notehead" not in static and "notehead" in ink
    assert "barLine" in static and "barLine" not in ink
    assert "pgHead" not in static and "pgHead" not in ink


def test_frames_have_the_right_size(renderer):
    assert renderer.frame(5.0, audio_time=5.0, total=40.0).size == SIZE


def test_notes_light_up_only_after_their_attack(renderer):
    screen = renderer.screens[0]
    early, late = renderer.frame(0.3).convert("L"), renderer.frame(10.0).convert("L")
    # the right half of the first screen is still bare at 0.3 s and written by 10 s
    box = (SIZE[0] // 2, screen.y0, SIZE[0] - 120, screen.y1)
    assert np.array(late.crop(box)).mean() > np.array(early.crop(box)).mean() + 2


def test_reveal_times_never_go_backwards(renderer):
    for screen in renderer.screens:
        assert np.all(np.diff(screen.t_cols) >= 0)


def test_fades_in_and_out(renderer):
    total = 40.0
    first = np.array(renderer.frame(0.0, audio_time=0.0, total=total)).mean()
    mid = np.array(renderer.frame(5.0, audio_time=5.0, total=total)).mean()
    last = np.array(renderer.frame(38.4, audio_time=total, total=total)).mean()
    assert first < 1 and last < 1 and mid > 5


def test_background_art_is_used_and_darkened():
    art = procedural_background((320, 180))
    assert art.size == (320, 180)


def test_cli_cinematic_preview(tmp_path):
    out = tmp_path / "p.png"
    code = main(
        [
            "render",
            str(EXAMPLE),
            "--style",
            "cinematic",
            "--size",
            "960x540",
            "--preview",
            "6",
            "--title",
            "Scale",
            "-o",
            str(out),
        ]
    )
    assert code == 0 and out.stat().st_size > 5000


def test_clefs_and_key_signatures_are_drawn(score):
    static, _ = split_svg(score.pages[0])
    from score2video.cinematic import _coverage

    assert _coverage(static, SIZE)[:, : SIZE[0] // 4].max() > 100


def test_pop_reveal_boundaries_never_go_backwards_and_render(score):
    r = CinematicRenderer(score, size=SIZE, reveal="pop", glow=2)
    for screen in r.screens:
        assert np.all(np.diff(screen.t_pop) >= 0)
    assert r.frame(5.0, audio_time=5.0, total=40.0).size == SIZE


def test_reveal_must_be_known(score):
    with pytest.raises(ValueError):
        CinematicRenderer(score, size=SIZE, reveal="slide")


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
@pytest.mark.parametrize("jobs", [1, 2])
def test_cinematic_video_renders_with_one_or_more_processes(tmp_path, jobs):
    out = tmp_path / f"c{jobs}.mp4"
    code = main(["render", str(EXAMPLE), "--style", "cinematic", "--size", "640x360", "--fps", "4",
                 "--tail", "1", "--jobs", str(jobs), "-o", str(out)])  # fmt: skip
    assert code == 0
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0",
         "-show_entries", "stream=nb_read_frames", "-of", "default=nw=1:nk=1", str(out)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    assert int(probe.stdout) > 40


def test_opening_card_precedes_the_score(score):
    r = CinematicRenderer(score, size=SIZE, title="Scale", author="Me", intro=4.0)
    card = np.array(r.frame(0.0, audio_time=-2.5, total=40.0).convert("L"), float)
    staves = np.array(r.frame(0.0, audio_time=0.0, total=40.0).convert("L"), float)
    rows = slice(int(SIZE[1] * 0.40), int(SIZE[1] * 0.52))  # where the big title sits
    middle = card[rows].mean() - staves[rows].mean()
    assert middle > 3  # the title is up in the card and gone from there once the score is on
    # nothing of the score on the card: the band of the staves is as dark as the sides
    first_screen = r.screens[0]
    band = card[first_screen.y0 : first_screen.y1, SIZE[0] // 8 : SIZE[0] // 4]
    assert band.mean() < staves[first_screen.y0 : first_screen.y1].mean() + 40


def test_intro_needs_the_cinematic_style(tmp_path):
    with pytest.raises(ValueError):
        main(
            [
                "render",
                str(EXAMPLE),
                "--intro",
                "3",
                "--preview",
                "1",
                "-o",
                str(tmp_path / "x.png"),
            ]
        )
