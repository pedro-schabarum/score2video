"""Load a score with Verovio: engraved SVG pages plus the playback timemap."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import verovio


@dataclass(frozen=True)
class Event:
    """One instant of the score where something starts sounding."""

    t: float  # seconds, in score time (the tempo written in the score)
    on: tuple[str, ...]  # element ids that start here
    measure_id: str | None  # set when this event opens a new measure (playback order)


@dataclass
class Score:
    pages: list[str]  # one SVG string per page
    events: list[Event]
    measure_ids: list[str] = field(default_factory=list)  # playback order, 1 entry per measure
    duration: float = 0.0  # seconds


def load_score(
    path: str | Path,
    *,
    width: int = 1920,
    height: int = 1080,
    scale: int = 80,
    systems_per_page: int | None = None,
) -> Score:
    """Engrave `path` (.musicxml / .xml / .mxl / .mei) on pages that map 1:1 to video pixels.

    Verovio sizes pages in its own units: the SVG comes out at (page_size * scale / 100) pixels,
    so we divide by the scale to get a page that is exactly `width` x `height` pixels.
    """
    tk = verovio.toolkit()
    options = {
        "pageWidth": round(width * 100 / scale),
        "pageHeight": round(height * 100 / scale),
        "scale": scale,
        "adjustPageHeight": False,
        "breaks": "auto",
        "footer": "none",
        "pageMarginLeft": 80,
        "pageMarginRight": 80,
        "pageMarginTop": 80,
        "pageMarginBottom": 80,
    }
    if systems_per_page:
        options["systemMaxPerPage"] = systems_per_page
    tk.setOptions(options)
    if not tk.loadFile(str(path)):
        raise ValueError(f"Verovio could not read {path}")

    pages = [tk.renderToSVG(n) for n in range(1, tk.getPageCount() + 1)]

    events: list[Event] = []
    measure_ids: list[str] = []
    duration = 0.0
    for item in tk.renderToTimemap({"includeMeasures": True, "includeRests": True}):
        t = item["tstamp"] / 1000.0
        duration = max(duration, t)  # the last entry only has "off" ids: it marks the end
        measure_id = item.get("measureOn")
        if measure_id:
            measure_ids.append(measure_id)
        on = tuple(item.get("on", ()))
        if on or measure_id:
            events.append(Event(t=t, on=on, measure_id=measure_id))

    return Score(pages=pages, events=events, measure_ids=measure_ids, duration=duration)
