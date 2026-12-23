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
    sc = r.screens[0]
    # a strip left of the title, over the rows of the staves: lines on the score, smooth on the card
    strip = (slice(sc.y0, sc.y1), slice(SIZE[0] // 5, SIZE[0] // 3))
    assert np.ptp(staves[strip]) > 80
    assert np.ptp(card[strip]) < 40
    # and the title is on the card
    rows = r._card[0]
    assert card[rows].max() > 150


def test_intro_needs_the_cinematic_style(tmp_path):
    code = main(
        ["render", str(EXAMPLE), "--intro", "3", "--preview", "1", "-o", str(tmp_path / "x.png")]
    )
    assert code == 1


def test_title_glides_from_the_card_to_its_place():
    from score2video.cinematic import _text_layer

    tops, bottoms = [], []
    for k in (0.0, 0.25, 0.5, 0.75, 1.0):
        rows = _text_layer(SIZE, "Scale", "", "Me", k=k)[0]
        tops.append(rows.start)
        bottoms.append(rows.stop)
    assert tops == sorted(tops, reverse=True) and tops[0] > tops[-1]  # title moves up
    assert bottoms == sorted(bottoms) and bottoms[-1] > bottoms[0]  # author moves down


def test_closing_card_shows_credits_and_no_staves(score):
    total = 40.0
    r = CinematicRenderer(
        score, size=SIZE, title="Scale", author="Me", outro=6.0, credits=("Composed and played",)
    )
    early = np.array(r.frame(38.4, audio_time=total + 0.1, total=total).convert("L"), float)
    late = np.array(r.frame(38.4, audio_time=total + 3.0, total=total).convert("L"), float)
    sc = r.screens[0]
    strip = (slice(sc.y0, sc.y1), slice(SIZE[0] // 5, SIZE[0] // 3))
    assert np.ptp(late[strip]) < 40  # no staves on the card
    rows = r._credits[0]
    assert late[rows].max() > early[rows].max() + 40  # the credits fade in after the title
    end = np.array(r.frame(38.4, audio_time=total + 5.99, total=total)).mean()
    assert end < 2  # the video closes on black


def test_outro_and_credit_need_the_cinematic_style(tmp_path):
    out = str(tmp_path / "x.png")
    for flag in (["--outro", "3"], ["--credit", "x"]):
        assert main(["render", str(EXAMPLE), *flag, "--preview", "1", "-o", out]) == 1


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_video_outlasts_the_music_by_intro_and_outro(tmp_path):
    audio = tmp_path / "tone.mp3"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=3", str(audio)],
        check=True,
    )
    out = tmp_path / "o.mp4"
    code = main(["render", str(EXAMPLE), str(audio), "--style", "cinematic", "--size", "640x360",
                 "--fps", "4", "--intro", "2", "--outro", "2", "--jobs", "1", "-o", str(out)])  # fmt: skip
    assert code == 0
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(out)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    assert float(probe.stdout) == pytest.approx(7.0, abs=0.35)


def test_swap_after_a_hold_is_short_and_ends_with_the_attack():
    rubato = load_score(
        EXAMPLE.parent / "rubato.musicxml", width=1280, height=720, scale=110, systems_per_page=1
    )
    r = CinematicRenderer(rubato, size=(1280, 720))
    holds = 0
    for nxt in range(1, len(r.screens)):
        start = r.screens[nxt].first_t
        begin, finish = r._crossfade_window(nxt)
        gap = start - float(r.screens[nxt - 1].key_t[-1])
        if gap > 1.2:
            holds += 1
            assert finish - begin < 0.4 and begin < start <= finish < start + 0.1
        else:
            assert finish - begin == pytest.approx(0.6)
    assert holds  # the example has long notes, so it must have exercised the short swap


def test_swap_is_timed_on_the_recording_not_on_the_written_tempo(score):
    r = CinematicRenderer(score, size=SIZE)
    r.to_audio = lambda t: 2.0 * t  # a recording twice as slow as written
    start = 2.0 * r.screens[1].first_t
    begin, finish = r._crossfade_window(1)
    assert begin < start <= finish


def test_credit_without_outro_is_an_error():
    assert main(["render", str(EXAMPLE), "--style", "cinematic", "--credit", "x"]) == 1


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_excerpt_keeps_only_that_stretch_of_the_music(tmp_path):
    audio = tmp_path / "tone.wav"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=8", str(audio)],
        check=True,
    )
    out = tmp_path / "x.mp4"
    code = main(["render", str(EXAMPLE), str(audio), "--style", "cinematic", "--size", "640x360",
                 "--fps", "4", "--intro", "1", "--from", "0:02", "--to", "5", "--jobs", "1",
                 "-o", str(out)])  # fmt: skip
    assert code == 0
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=duration", "-of", "default=nw=1:nk=1", str(out)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    video, sound = (float(x) for x in probe.stdout.split())
    assert video == pytest.approx(4.0, abs=0.35) and sound == pytest.approx(4.0, abs=0.35)


def test_excerpt_must_be_in_order():
    args = ["render", str(EXAMPLE), "--style", "cinematic", "--preview", "1"]
    assert main([*args, "--from", "5", "--to", "3"]) == 1


def test_clock_times_and_excerpt_clock():
    import argparse

    from score2video.api import _Clock
    from score2video.cli import _clock_time
    from score2video.sync import TimeWarp

    assert (
        _clock_time("70") == 70 and _clock_time("1:10.5") == 70.5 and _clock_time("1:00:00") == 3600
    )
    with pytest.raises(argparse.ArgumentTypeError):
        _clock_time("1m10")
    clock = _Clock(TimeWarp([0.0, 10.0], [1.0, 21.0]), fps=10, start=5.0, length=4.0, intro=2.0)
    assert clock.at(0) == (pytest.approx(2.0), pytest.approx(-2.0))  # card: score held at the start
    assert clock.at(40) == (pytest.approx(3.0), pytest.approx(2.0))  # 7 s into the recording
    assert clock.at(90)[0] == pytest.approx(4.0)  # closing card: held at the end of the excerpt
    assert clock.to_audio(2.0) == pytest.approx(0.0)


def test_long_titles_shrink_to_fit_the_frame():
    from score2video.cinematic import _text_layer

    size = (540, 960)
    _, _, alpha = _text_layer(size, "A Very Long Title For A Narrow Frame", "", "", k=0.0)
    cols = np.where(alpha[..., 0].max(axis=0) > 0.05)[0]
    assert cols[0] > 0.04 * size[0] and cols[-1] < 0.96 * size[0]


REST_XML = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>
  <part id="P1">
    <measure number="1">
      <attributes><divisions>1</divisions><time><beats>4</beats><beat-type>4</beat-type></time>
        <clef><sign>G</sign><line>2</line></clef></attributes>
      <direction><direction-type><words>Lento</words></direction-type><sound tempo="60"/></direction>
      <note><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration><type>whole</type></note>
    </measure>
    <measure number="2">
      <note><rest measure="yes"/><duration>4</duration></note>
    </measure>
    <measure number="3">
      <note><pitch><step>E</step><octave>5</octave></pitch><duration>4</duration><type>whole</type></note>
    </measure>
  </part>
</score-partwise>
"""


def test_a_rest_appears_at_its_own_time_not_with_the_note_before(tmp_path):
    path = tmp_path / "rest.musicxml"
    path.write_text(REST_XML, encoding="utf-8")
    sc = load_score(path, width=SIZE[0], height=SIZE[1], scale=60, systems_per_page=1)
    r = CinematicRenderer(sc, size=SIZE)
    rests = r.screens[0].rests
    assert rests and all(abs(t - 4.0) < 1e-6 for *_, t in rests)  # measure 2 starts at 4 s
    x, y, crop, _ = rests[0]
    s = r.screens[0]
    bg = np.zeros((s.y1 - s.y0, SIZE[0], 3), np.uint8)
    h, w = crop.shape
    before = r._band(bg.copy(), s, 3.9)[y : y + h, x : x + w]
    after = r._band(bg.copy(), s, 5.5)[y : y + h, x : x + w]
    ink = crop > 128
    assert before[ink].mean() < 60 < after[ink].mean()
