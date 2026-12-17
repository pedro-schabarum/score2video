"""Where the window onto a long, single-system score sits at each moment (scrolling layouts).

The score is engraved as one strip wider than the video; a frame shows the columns
`[left, left + view)` of it. Two ways to move that window:

* ``scroll``: the strip runs continuously so the music is always read at a fixed point, about a
  third of the way across. The path is smoothed over a fraction of a second, so the motion does not
  jerk where the notes are spaced unevenly, and it slows down and stops with the music.
* ``slide``: the strip stays still while the music crosses the screen; when it gets near the right
  edge, the strip slides left (eased, under a second) to bring the next passage in.

Times are score times, the same clock the notes light up on.
"""

from __future__ import annotations

import numpy as np

MODES = ("scroll", "slide")
READ_AT = 0.33  # scroll: the reading point, as a fraction of the width
SMOOTH = 0.35  # scroll: seconds of smoothing of the path
STEP = 0.02  # seconds between samples of the precomputed path
SLIDE_AT = 0.78  # slide: the move starts when the music gets this far across...
SLIDE_TO = 0.12  # ... and brings that point back to here
SLIDE_TIME = 0.8  # seconds the slide takes


def _ease(u: np.ndarray) -> np.ndarray:
    u = np.clip(u, 0.0, 1.0)
    return u * u * (3 - 2 * u)


def _increasing(t: np.ndarray, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Keep the cursor points that move forward in both time and space (chords share an x)."""
    keep_t, keep_x = [t[0]], [x[0]]
    for ti, xi in zip(t[1:], x[1:]):
        if ti > keep_t[-1] and xi > keep_x[-1]:
            keep_t.append(ti)
            keep_x.append(xi)
    return np.array(keep_t), np.array(keep_x)


class Viewport:
    def __init__(
        self,
        key_t: np.ndarray,
        key_x: np.ndarray,
        *,
        strip_width: int,
        view_width: int,
        mode: str = "scroll",
        lead: float = 0.0,
    ) -> None:
        """`lead`: pixels at the left edge that are covered (the fixed clef and key signature);
        the music is never brought to rest under them."""
        if mode not in MODES:
            raise ValueError(f"scrolling mode must be one of {', '.join(MODES)}")
        self.view = view_width
        self.read_at = max(READ_AT * view_width, lead + 0.1 * view_width)
        self.slide_to = max(SLIDE_TO * view_width, lead + 0.05 * view_width)
        self.limit = max(strip_width - view_width, 0)
        key_t, key_x = _increasing(np.asarray(key_t, float), np.asarray(key_x, float))
        self.times = np.arange(key_t[0] - 3.0, key_t[-1] + 3.0, STEP)
        x = np.interp(self.times, key_t, key_x)
        if mode == "scroll":
            left = np.clip(x - self.read_at, 0, self.limit)
            radius = int(3 * SMOOTH / STEP)
            kernel = np.exp(-0.5 * (np.arange(-radius, radius + 1) * STEP / SMOOTH) ** 2)
            padded = np.pad(left, radius, mode="edge")
            left = np.convolve(padded, kernel / kernel.sum(), mode="valid")
        else:
            left = self._slides(key_t, key_x)
        self.left = np.clip(left, 0, self.limit)

    def _slides(self, key_t: np.ndarray, key_x: np.ndarray) -> np.ndarray:
        """Piecewise-still path: one eased slide each time the music nears the right edge."""
        left = np.zeros_like(self.times)
        at = 0.0
        while at < self.limit:
            trigger_x = at + SLIDE_AT * self.view
            if trigger_x > key_x[-1]:
                break  # the rest of the piece fits on this screen
            t = float(np.interp(trigger_x, key_x, key_t))
            to = min(trigger_x - self.slide_to, self.limit)
            u = (self.times - (t - SLIDE_TIME / 2)) / SLIDE_TIME
            left += (to - at) * _ease(u)
            at = to
        return left

    def at(self, t: float) -> int:
        """First column of the strip shown at score time `t`."""
        return round(float(np.interp(t, self.times, self.left)))
