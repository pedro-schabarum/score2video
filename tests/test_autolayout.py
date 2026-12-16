import pytest

from score2video.autolayout import choose_layout
from score2video.score import load_score, page_durations

from .conftest import EXAMPLE

PRESTO = EXAMPLE.parent / "presto.musicxml"  # 32 fast measures at quarter = 200 (1.2 s each)


def test_page_durations_cover_the_whole_piece():
    durations = page_durations(PRESTO, scale=100, systems_per_page=2)
    assert sum(durations) == pytest.approx(38.4)


def test_fixed_big_layout_flips_pages_too_fast_on_a_fast_piece():
    durations = page_durations(PRESTO, scale=120, systems_per_page=1)
    assert min(durations) < 3  # the problem: a new screen every ~2.4 s


def test_auto_layout_keeps_short_pages_above_the_goal():
    layout = choose_layout(PRESTO, min_page_seconds=5.0)
    assert layout.reached_goal
    assert layout.page_seconds >= 5.0
    assert layout.scale < 120 or layout.systems_per_page != 1  # it had to give something up


def test_auto_layout_keeps_the_largest_notation_when_the_music_is_slow():
    layout = choose_layout(EXAMPLE, min_page_seconds=1.0)  # any layout is fine: take the biggest
    assert (layout.scale, layout.systems_per_page) == (120, 1)


def test_auto_layout_reports_when_the_goal_cannot_be_reached():
    layout = choose_layout(PRESTO, min_page_seconds=60.0)
    assert not layout.reached_goal
    assert layout.page_seconds > 0


def test_running_page_number_is_removed_after_the_first_page():
    score = load_score(PRESTO, scale=100, systems_per_page=2)
    assert len(score.pages) > 1
    assert all("pgHead" not in page for page in score.pages[1:])
