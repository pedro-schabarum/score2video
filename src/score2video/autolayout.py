"""Pick a page layout so that no page flies by too quickly.

Few measures per screen reads well in slow music but flips pages every couple of seconds in fast
music. Here we try layouts from the most legible (large notation, one system) to the densest and
keep the first one whose short pages are still long enough.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .score import page_durations


@dataclass(frozen=True)
class Layout:
    scale: int
    systems_per_page: int | None  # None: as many as fit
    page_seconds: float  # the short end of the page durations (10th percentile)
    pages: int
    reached_goal: bool

    def describe(self) -> str:
        systems = (
            "as many systems as fit"
            if self.systems_per_page is None
            else (
                f"{self.systems_per_page} system{'s' if self.systems_per_page > 1 else ''} per page"
            )
        )
        return f"scale {self.scale}, {systems}, {self.pages} pages, shortest ~{self.page_seconds:.1f} s"


def _short_end(durations: list[float]) -> float:
    """10th percentile of the page durations, leaving out the last page (it ends with the piece,
    so it can be short without being a problem)."""
    body = sorted(durations[:-1] or durations)
    return body[int(0.1 * (len(body) - 1))]


def choose_layout(
    path: str | Path,
    *,
    width: int = 1920,
    height: int = 1080,
    min_page_seconds: float = 5.0,
    max_scale: int = 120,
    min_scale: int = 60,
    step: int = 10,
    systems: tuple[int | None, ...] = (1, 2, None),
) -> Layout:
    """First layout (largest notation first) whose short pages last at least `min_page_seconds`.
    If none does, the layout with the longest short pages; `reached_goal` is then False."""
    best: Layout | None = None
    for scale in range(max_scale, min_scale - 1, -step):
        for n_systems in systems:
            durations = page_durations(
                path, width=width, height=height, scale=scale, systems_per_page=n_systems
            )
            short = _short_end(durations)
            candidate = Layout(scale, n_systems, short, len(durations), short >= min_page_seconds)
            if candidate.reached_goal:
                return candidate
            if best is None or short > best.page_seconds:
                best = candidate
    assert best is not None
    return best
