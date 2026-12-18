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
