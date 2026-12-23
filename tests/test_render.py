import shutil
import subprocess

import pytest
from PIL import Image

from score2video.cli import main
from score2video.frames import FrameRenderer
from score2video.layout import parse_page
from score2video.score import load_score

from .conftest import EXAMPLE

SIZE = (960, 540)


@pytest.fixture(scope="module")
def score():
    return load_score(EXAMPLE, width=SIZE[0], height=SIZE[1], scale=50)


def test_score_has_expected_shape(score):
    assert len(score.measure_ids) == 16
    assert score.duration == pytest.approx(38.4)  # 64 quarter notes at 100 bpm


def test_every_timemap_note_is_located_on_the_page(score):
    layouts = [parse_page(svg) for svg in score.pages]
    located = {i for layout in layouts for i in layout.elements}
    assert all(i in located for event in score.events for i in event.on)
    assert all(layout.width == SIZE[0] and layout.height == SIZE[1] for layout in layouts)


def test_cursor_moves_right_within_a_system_and_never_back(score):
    renderer = FrameRenderer(score, size=SIZE)
    xs = []
    for t in (0.1, 0.5, 1.0, 1.5, 2.0, 2.3):  # all inside the first system
        key, x = renderer.timeline.at(t)
        xs.append((key.system, x))
    assert {s for s, _ in xs} == {0}
    assert [x for _, x in xs] == sorted(x for _, x in xs)


def test_frame_has_requested_size_and_cursor_pixels(score):
    renderer = FrameRenderer(score, size=SIZE, accent="#ff0000")
    frame = renderer.frame(5.5)
    assert frame.size == SIZE
    assert frame.tobytes() != renderer.frame(30.0).tobytes()


def test_cli_info(capsys):
    assert main(["info", str(EXAMPLE)]) == 0
    assert "measures: 16" in capsys.readouterr().out


def test_cli_preview_writes_png(tmp_path):
    out = tmp_path / "p.png"
    code = main(["render", str(EXAMPLE), "--preview", "3", "--size", "960x540", "-o", str(out)])
    assert code == 0
    assert Image.open(out).size == SIZE


def test_cli_reports_unreadable_score(tmp_path, capsys):
    bad = tmp_path / "bad.musicxml"
    bad.write_text("not xml")
    assert main(["info", str(bad)]) == 1
    assert "error:" in capsys.readouterr().err


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_end_to_end_video_with_audio(tmp_path):
    audio = tmp_path / "tone.mp3"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=3", str(audio)],
        check=True,
    )
    out = tmp_path / "out.mp4"
    code = main(
        ["render", str(EXAMPLE), str(audio), "-o", str(out), "--size", "640x360", "--fps", "5"]
    )
    assert code == 0
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(out)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    assert float(probe.stdout) == pytest.approx(3.0, abs=0.3)


def test_one_system_per_page_gives_more_pages_and_centres_content():
    default = load_score(EXAMPLE, width=SIZE[0], height=SIZE[1], scale=50)
    one = load_score(EXAMPLE, width=SIZE[0], height=SIZE[1], scale=50, systems_per_page=1)
    assert len(one.pages) >= len(default.pages)
    renderer = FrameRenderer(one, size=SIZE, center=True)
    assert renderer.frame(5.5).size == SIZE
    assert all(len(layout.systems) == 1 for layout in renderer.layouts)


def test_default_scale_follows_the_video_height(monkeypatch, tmp_path):
    from score2video import api, cli

    seen = {}
    real = api.load_score

    def spy(path, **kw):
        seen.update(kw)
        return real(path, **kw)

    monkeypatch.setattr(api, "load_score", spy)
    out = tmp_path / "p.png"
    args = ["render", str(EXAMPLE), "--style", "cinematic", "--size", "960x540"]
    assert cli.main([*args, "--preview", "1", "-o", str(out)]) == 0
    assert seen["scale"] == 55


def test_default_scale_follows_the_smaller_side_for_vertical_video(monkeypatch, tmp_path):
    from score2video import api, cli

    seen = {}
    real = api.load_score

    def spy(path, **kw):
        seen.update(kw)
        return real(path, **kw)

    monkeypatch.setattr(api, "load_score", spy)
    args = ["render", str(EXAMPLE), "--style", "cinematic", "--size", "540x960"]
    assert cli.main([*args, "--preview", "1", "-o", str(tmp_path / "v.png")]) == 0
    assert seen["scale"] == 47  # as for 960x540 (55), a little smaller to fit 3 measures


def test_a_key_change_along_the_strip_changes_the_fixed_header(tmp_path):
    import re

    from score2video.layout import key_changes
    from score2video.score import load_score

    from .conftest import EXAMPLE

    src = EXAMPLE.read_text(encoding="utf-8")
    src = re.sub(r"<fifths>-?\d+</fifths>", "<fifths>-3</fifths>", src, count=1)
    third = [m.start() for m in re.finditer(r"<measure ", src)][2]
    at = src.index(">", third) + 1
    src = src[:at] + "<attributes><key><fifths>2</fifths></key></attributes>" + src[at:]
    path = tmp_path / "k.musicxml"
    path.write_text(src, encoding="utf-8")
    strip = load_score(path, strip=True).pages[0]
    changes = key_changes(strip)
    assert len(changes) == 1
    x, variant = changes[0]
    assert x > 0
    opening = variant[variant.index('class="keySig"') :][:800]
    assert opening.count("#E262") == 2 and "#E260" not in opening  # two sharps, no flats
