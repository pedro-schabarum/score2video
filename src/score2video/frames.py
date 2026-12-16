"""Draw frames: the engraved page plus a cursor and the current measure highlighted."""

from __future__ import annotations

import io
import re
from bisect import bisect_right
from dataclasses import dataclass

import resvg_py
from PIL import Image, ImageColor, ImageDraw

from .layout import PageLayout, parse_page
from .score import Score

# Verovio writes metronome notes and the like as SMuFL private-use characters set in a music font
# it embeds with @font-face, which the rasterizer ignores. Swap the common ones for plain Unicode.
_SMUFL_TEXT = {
    "": "\U0001d15d",  # whole note
    "": "\U0001d15e",  # half note
    "": "♩",  # quarter note
    "": "♪",  # eighth note
    "": ".",  # augmentation dot
}
_MUSIC_TSPAN = re.compile(r'(<tspan font-family=")\w+(" font-size="\d+px">)([^<]*)(</tspan>)')


def _plain_unicode_glyphs(svg: str) -> str:
    def swap(m: re.Match) -> str:
        text = "".join(_SMUFL_TEXT.get(c, c) for c in m.group(3))
        return f"{m.group(1)}DejaVu Sans, Segoe UI Symbol, Arial Unicode MS, sans-serif{m.group(2)}{text}{m.group(4)}"

    return _MUSIC_TSPAN.sub(swap, svg)


THEMES = {
    "light": {"bg": "#faf7f0", "ink": "#111111", "accent": "#c0392b"},
    "dark": {"bg": "#12101a", "ink": "#e8e0d0", "accent": "#e0b050"},
}


@dataclass(frozen=True)
class Key:
    t: float  # score seconds
    page: int
    system: int
    x: float
    measure_id: str


class Timeline:
    """Where the cursor is at any score time, built from the timemap and the SVG layout."""

    def __init__(self, score: Score, layouts: list[PageLayout]) -> None:
        located = {
            el_id: (page, *data)
            for page, layout in enumerate(layouts)
            for el_id, data in layout.elements.items()
        }
        keys: list[Key] = []
        for event in score.events:
            hits = [located[i] for i in event.on if i in located]
            if hits:
                page, x, system, measure_id = min(hits, key=lambda h: h[1])
                keys.append(Key(event.t, page, system, x, measure_id))
        if not keys:
            raise ValueError("no notes could be located in the engraved score")
        self.keys = keys
        self._times = [k.t for k in keys]

    def at(self, score_time: float) -> tuple[Key, float]:
        """Return (key the cursor is on, interpolated x)."""
        i = max(bisect_right(self._times, score_time) - 1, 0)
        key = self.keys[i]
        if i + 1 < len(self.keys):
            nxt = self.keys[i + 1]
            if (nxt.page, nxt.system) == (key.page, key.system) and score_time > key.t:
                frac = min((score_time - key.t) / (nxt.t - key.t), 1.0)
                return key, key.x + (nxt.x - key.x) * frac
        return key, key.x


class FrameRenderer:
    def __init__(
        self,
        score: Score,
        *,
        size: tuple[int, int] = (1920, 1080),
        theme: str = "light",
        accent: str | None = None,
        center: bool = False,
    ) -> None:
        palette = THEMES[theme]
        self.size = size
        self.accent = ImageColor.getrgb(accent or palette["accent"])
        self.layouts = [parse_page(svg) for svg in score.pages]
        self.timeline = Timeline(score, self.layouts)

        bg = ImageColor.getrgb(palette["bg"])
        self._pages: list[Image.Image] = []
        self._dy: list[int] = []  # vertical shift applied to each page when centring
        for svg in score.pages:
            svg = _plain_unicode_glyphs(svg)
            ink = palette["ink"]  # strokes use currentColor, glyphs rely on the inherited fill
            svg = svg.replace('color="black"', f'color="{ink}" fill="{ink}"', 1)
            png = resvg_py.svg_to_bytes(svg_string=svg, width=size[0], height=size[1])
            page = Image.open(io.BytesIO(bytes(png))).convert("RGBA")
            dy = 0
            if center and (box := page.getchannel("A").getbbox()):
                dy = round(size[1] / 2 - (box[1] + box[3]) / 2)  # middle of the ink -> middle
            canvas = Image.new("RGBA", size, bg + (255,))
            canvas.alpha_composite(page, (0, dy))
            self._pages.append(canvas.convert("RGB"))
            self._dy.append(dy)

    def frame(
        self, score_time: float, *, audio_time: float | None = None, total: float | None = None
    ) -> Image.Image:
        key, x = self.timeline.at(score_time)
        layout = self.layouts[key.page]
        system = layout.systems[key.system]
        measure = layout.measures.get(key.measure_id)

        base = self._pages[key.page]
        dy = self._dy[key.page]
        top, bottom = int(system.y0 + dy) - 6, int(system.y1 + dy) + 6
        band = base.crop((0, top, self.size[0], bottom)).convert("RGBA")
        overlay = Image.new("RGBA", band.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        if measure:
            draw.rectangle((measure.x0, 0, measure.x1, band.height), fill=self.accent + (38,))
        draw.rectangle((x - 1.5, 0, x + 1.5, band.height), fill=self.accent + (235,))

        out = base.copy()
        out.paste(Image.alpha_composite(band, overlay).convert("RGB"), (0, top))
        return out
