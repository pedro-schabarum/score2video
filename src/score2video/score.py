"""Load a score with Verovio: engraved SVG pages plus the playback timemap."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

import verovio

_SVG_NS = "http://www.w3.org/2000/svg"
verovio.enableLog(verovio.LOG_ERROR)  # layout warnings (tight justification...) are only noise here
ET.register_namespace("", _SVG_NS)
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")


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
    notes: list[tuple[float, float, int]] = field(default_factory=list)  # (start s, length s, MIDI)
    rest_times: dict[str, float] = field(default_factory=dict)  # rest id -> start, seconds


def _engrave(
    path: str | Path,
    width: int,
    height: int,
    scale: int,
    systems_per_page: int | None,
    strip: bool = False,
) -> verovio.toolkit:
    """Load `path` into a Verovio toolkit laid out on `width` x `height` pixel pages.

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
        # staves marked as optional in the file (reductions from `score2video reduce`) are
        # hidden where they are empty; other scores are not affected
        "condense": "encoded",
        "condenseFirstPage": True,
        "systemDivider": "none",
        # element ids from a checksum of the file: the same file gives the same ids in every
        # process, so a page drawn by one and note times computed by another still match
        "xmlIdChecksum": True,
    }
    if strip:  # the whole piece on one long system, for the scrolling layouts
        options["breaks"] = "none"
    elif _is_reduction(path):
        # a reduction starts a system where its layout changes (melody, blocks, layers): keep
        # those breaks, so each system only shows the staves it uses
        options["breaks"] = "smart"
        options["breaksSmartSb"] = 0.0
    elif systems_per_page:
        options["systemMaxPerPage"] = systems_per_page
    tk.setOptions(options)
    if not tk.loadFile(str(path)):
        raise ValueError(f"Verovio could not read {path}")
    if options["breaks"] == "smart" and systems_per_page == 1:
        _one_system_per_page(tk, Path(path))
    return tk


def _one_system_per_page(tk: verovio.toolkit, path: Path) -> None:
    """Smart breaks ignore `systemMaxPerPage`, and two short systems of a reduction can share a
    screen. Lay out once, note the measure that opens each system, then lay out again with a
    page break before each of them and only the encoded breaks."""
    starts: list[str] = []
    for n in range(1, tk.getPageCount() + 1):
        for g in ET.fromstring(tk.renderToSVG(n)).iter():
            if "system" in g.get("class", "").split():
                first = next((m for m in g.iter() if "measure" in m.get("class", "").split()), None)
                if first is not None and first.get("id"):
                    starts.append(first.get("id"))
    if tk.getPageCount() == len(starts):
        return  # already one system per page
    text = re.sub(r"<sb\b[^>]*/>", "", path.read_text(encoding="utf-8"))  # a pb opens a system
    for mid in starts[1:]:
        text = re.sub(rf'(<measure\b[^>]*xml:id="{re.escape(mid)}")', r"<pb/>\1", text, count=1)
    tk.setOptions({"breaks": "encoded"})
    if not tk.loadData(text):
        raise ValueError(f"Verovio could not read {path}")


def _is_reduction(path: str | Path) -> bool:
    """An MEI written by `score2video reduce` (its staves may hide)."""
    if Path(path).suffix.lower() != ".mei":
        return False
    with open(path, encoding="utf-8", errors="ignore") as f:
        return 'optimize="true"' in f.read(20000)


def _without_running_header(svg: str) -> str:
    """Drop the page header Verovio adds from the second page on (just a page number)."""
    root = ET.fromstring(svg)
    for parent in root.iter():
        for child in list(parent):
            if "pgHead" in child.get("class", "").split():
                parent.remove(child)
    return ET.tostring(root, encoding="unicode")


def load_score(
    path: str | Path,
    *,
    width: int = 1920,
    height: int = 1080,
    scale: int = 80,
    systems_per_page: int | None = None,
    strip: bool = False,
) -> Score:
    """Engrave `path` (.musicxml / .xml / .mxl / .mei) on pages that map 1:1 to video pixels.
    With `strip`, the whole piece is one long system on a single page, as wide as it needs."""
    tk = _engrave(path, width, height, scale, systems_per_page, strip)
    pages = [tk.renderToSVG(n) for n in range(1, tk.getPageCount() + 1)]
    pages[1:] = [_without_running_header(svg) for svg in pages[1:]]

    events: list[Event] = []
    measure_ids: list[str] = []
    rest_times: dict[str, float] = {}
    duration = 0.0
    for item in tk.renderToTimemap({"includeMeasures": True, "includeRests": True}):
        t = item["tstamp"] / 1000.0
        duration = max(duration, t)  # the last entry only has "off" ids: it marks the end
        measure_id = item.get("measureOn")
        if measure_id:
            measure_ids.append(measure_id)
        for rest in item.get("restsOn", ()):
            rest_times[rest] = t
        on = tuple(item.get("on", ()))
        if on or measure_id:
            events.append(Event(t=t, on=on, measure_id=measure_id))

    notes = []
    for ev in events:
        for el in ev.on:
            midi = tk.getMIDIValuesForElement(el)
            if midi and midi.get("pitch"):
                notes.append((ev.t, midi.get("duration", 0) / 1000.0, int(midi["pitch"])))

    return Score(
        pages=pages,
        events=events,
        measure_ids=measure_ids,
        duration=duration,
        notes=notes,
        rest_times=rest_times,
    )


def timemap_warning(score: Score, limit: int = 5) -> str | None:
    """A timemap that goes backwards (a measure that starts before the one played before it)
    comes from a score Verovio could not import cleanly, often around tuplets or voices.
    Video and sync made from it make no sense, so say so; None when the timemap is sound."""
    starts = [(n, e.t) for n, e in enumerate((e for e in score.events if e.measure_id), 1)]
    bad = [(n, t, tp) for (_, tp), (n, t) in pairwise(starts) if t <= tp]
    if not bad:
        return None
    shown = ", ".join(f"m. {n} at {t:.2f} s after {tp:.2f} s" for n, t, tp in bad[:limit])
    more = f" and {len(bad) - limit} more" if len(bad) > limit else ""
    return (
        f"the score's timemap goes backwards in {len(bad)} measure(s) ({shown}{more}). "
        "Verovio did not import this score cleanly (tuplets, voices or repeats are the usual "
        "cause); the video and any sync will be wrong. Re-export the MusicXML, or try MEI."
    )


def page_durations(
    path: str | Path,
    *,
    width: int = 1920,
    height: int = 1080,
    scale: int = 80,
    systems_per_page: int | None = None,
) -> list[float]:
    """How long (in score seconds) each page stays on screen with this layout.

    Cheaper than `load_score`: it lays the score out but renders no SVG."""
    tk = _engrave(path, width, height, scale, systems_per_page)
    tk.getPageCount()  # forces the layout
    first: dict[int, float] = {}
    end = 0.0
    for item in tk.renderToTimemap({"includeMeasures": True}):
        t = item["tstamp"] / 1000.0
        end = max(end, t)
        if measure_id := item.get("measureOn"):
            first.setdefault(tk.getPageWithElement(measure_id), t)
    starts = [first[page] for page in sorted(first)]
    return [b - a for a, b in zip(starts, starts[1:] + [end])]
