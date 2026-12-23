"""Read element positions out of Verovio's SVG so we can draw a cursor over it."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

SVG = "{http://www.w3.org/2000/svg}"
_TRANSLATE = re.compile(r"translate\(\s*(-?[\d.]+)[ ,]+\s*(-?[\d.]+)\s*\)")
_STAFF_LINE = re.compile(r"M\s*(-?[\d.]+)\s+(-?[\d.]+)\s+L\s*(-?[\d.]+)\s+(-?[\d.]+)")


@dataclass(frozen=True)
class SystemBox:
    y0: float
    y1: float  # vertical extent of all staves of the system, in pixels


@dataclass(frozen=True)
class MeasureBox:
    system: int
    x0: float
    x1: float


@dataclass
class PageLayout:
    width: int
    height: int
    systems: list[SystemBox] = field(default_factory=list)
    measures: dict[str, MeasureBox] = field(default_factory=dict)
    # id of a note/rest -> (x in pixels, system index, measure id)
    elements: dict[str, tuple[float, int, str]] = field(default_factory=dict)


def _classes(el: ET.Element) -> set[str]:
    return set(el.get("class", "").split())


def parse_page(svg: str) -> PageLayout:
    """Map Verovio's SVG user units to pixels and collect systems, measures and notes."""
    root = ET.fromstring(svg)
    width = float(root.get("width", "0").removesuffix("px"))
    height = float(root.get("height", "0").removesuffix("px"))

    inner = next(e for e in root.iter(f"{SVG}svg") if "definition-scale" in _classes(e))
    view_w = float(inner.get("viewBox").split()[2])
    k = width / view_w  # pixels per SVG unit

    margin = next(e for e in inner.iter(f"{SVG}g") if "page-margin" in _classes(e))
    mx, my = map(float, _TRANSLATE.search(margin.get("transform", "translate(0,0)")).groups())

    layout = PageLayout(width=round(width), height=round(height))

    for s_idx, system in enumerate(e for e in margin.iter(f"{SVG}g") if "system" in _classes(e)):
        ys: list[float] = []
        for measure in (e for e in system.iter(f"{SVG}g") if "measure" in _classes(e)):
            xs: list[float] = []
            for staff in (c for c in measure if "staff" in _classes(c)):
                for path in staff.findall(f"{SVG}path"):  # direct children only: the 5 staff lines
                    m = _STAFF_LINE.match(path.get("d", ""))
                    if m:
                        x0, y0, x1, _ = map(float, m.groups())
                        xs += [(x0 + mx) * k, (x1 + mx) * k]
                        ys.append((y0 + my) * k)
            if xs:
                layout.measures[measure.get("id")] = MeasureBox(s_idx, min(xs), max(xs))

            for el in measure.iter(f"{SVG}g"):
                cls = _classes(el)
                if cls & {"note", "rest", "mRest"} and el.get("id"):
                    use = next(el.iter(f"{SVG}use"), None)
                    if use is None:
                        continue
                    t = _TRANSLATE.search(use.get("transform", ""))
                    if t:
                        layout.elements[el.get("id")] = (
                            (float(t.group(1)) + mx) * k,
                            s_idx,
                            measure.get("id"),
                        )
        if ys:
            pad = 18.0
            layout.systems.append(SystemBox(min(ys) - pad, max(ys) + pad))
        else:
            layout.systems.append(SystemBox(0.0, 0.0))
    return layout


NATURAL = "E261"  # SMuFL natural: a key change's cancellations stay out of the fixed header
KEY_AFTER_CLEF = 645  # SVG units from a clef to the first accidental of the key after it


def key_changes(svg: str) -> list[tuple[float, str]]:
    """Key signatures that change along a strip, for the fixed clef and key at its left edge.

    For each change: (its x in pixels, a copy of the SVG whose opening key signatures are the
    new ones). The scrolling layouts swap their header to it once the change has passed under.
    """
    root = ET.fromstring(svg)
    width = float(root.get("width", "0").removesuffix("px"))
    inner = next(e for e in root.iter(f"{SVG}svg") if "definition-scale" in _classes(e))
    k = width / float(inner.get("viewBox").split()[2])
    margin = next(e for e in inner.iter(f"{SVG}g") if "page-margin" in _classes(e))
    mx = float(_TRANSLATE.search(margin.get("transform", "translate(0,0)")).group(1))

    def first_x(el: ET.Element) -> float | None:
        for use in el.iter(f"{SVG}use"):
            t = _TRANSLATE.search(use.get("transform", ""))
            if t:
                return float(t.group(1))
        return None

    measures = [e for e in margin.iter(f"{SVG}g") if "measure" in _classes(e)]
    if not measures:
        return []

    def keys(measure: ET.Element) -> list[ET.Element | None]:
        out = []
        for staff in (c for c in measure if "staff" in _classes(c)):
            out.append(next((g for g in staff if "keySig" in _classes(g)), None))
        return out

    opening = measures[0]
    start_keys = keys(opening)
    clefs = [
        next((g for g in staff if "clef" in _classes(g)), None)
        for staff in (c for c in opening if "staff" in _classes(c))
    ]
    changes: list[tuple[float, str]] = []
    for idx, measure in enumerate(measures[1:], start=1):
        found = keys(measure)
        if not any(g is not None for g in found):
            continue
        xs = [first_x(g) for g in found if g is not None and first_x(g) is not None]
        x_px = ((min(xs) if xs else 0.0) + mx) * k
        copy = ET.fromstring(svg)
        c_inner = next(e for e in copy.iter(f"{SVG}svg") if "definition-scale" in _classes(e))
        c_margin = next(e for e in c_inner.iter(f"{SVG}g") if "page-margin" in _classes(e))
        c_opening = next(e for e in c_margin.iter(f"{SVG}g") if "measure" in _classes(e))
        c_measure = [e for e in c_margin.iter(f"{SVG}g") if "measure" in _classes(e)][idx]
        c_staves = [c for c in c_opening if "staff" in _classes(c)]
        new_staves = [c for c in c_measure if "staff" in _classes(c)]
        for n, (staff, new) in enumerate(zip(c_staves, new_staves)):
            new_key = next((g for g in new if "keySig" in _classes(g)), None)
            if new_key is None:
                continue
            old_key = next((g for g in staff if "keySig" in _classes(g)), None)
            if old_key is None:
                old_key = ET.SubElement(staff, f"{SVG}g", {"class": "keySig"})
            ref = (
                first_x(start_keys[n])
                if n < len(start_keys) and start_keys[n] is not None
                else None
            )
            if ref is None:
                clef_x = first_x(clefs[n]) if n < len(clefs) and clefs[n] is not None else None
                ref = (clef_x if clef_x is not None else 0.0) + KEY_AFTER_CLEF
            new_x = first_x(new_key)
            if new_x is None:  # back to no accidentals
                for child in list(old_key):
                    old_key.remove(child)
                continue
            dx = ref - new_x
            for child in list(old_key):
                old_key.remove(child)
            for acc in new_key:
                use = next(acc.iter(f"{SVG}use"), None)
                if use is None or NATURAL in use.get("{http://www.w3.org/1999/xlink}href", ""):
                    continue
                moved = ET.fromstring(ET.tostring(acc))
                for u in moved.iter(f"{SVG}use"):
                    t = _TRANSLATE.search(u.get("transform", ""))
                    if t:
                        x, y = float(t.group(1)) + dx, t.group(2)
                        u.set(
                            "transform",
                            _TRANSLATE.sub(f"translate({x:g}, {y})", u.get("transform"), 1),
                        )
                old_key.append(moved)
        changes.append((x_px, ET.tostring(copy, encoding="unicode")))
    return changes
