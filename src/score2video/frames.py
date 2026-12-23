"""Draw frames: the engraved page plus a cursor and the current measure highlighted."""

from __future__ import annotations

import io
import re
from bisect import bisect_right
from dataclasses import dataclass

import numpy as np
import resvg_py
from PIL import Image, ImageColor, ImageDraw

from .layout import PageLayout, key_changes, parse_page
from .score import Score
from .viewport import Viewport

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
        self.rest_times = score.rest_times  # rests keep their own start time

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
        scroll: str | None = None,
    ) -> None:
        palette = THEMES[theme]
        self.size = size
        self.accent = ImageColor.getrgb(accent or palette["accent"])
        self.layouts = [parse_page(svg) for svg in score.pages]
        self.timeline = Timeline(score, self.layouts)
        if scroll and len(score.pages) != 1:
            raise ValueError(
                "scrolling needs the score engraved as one strip (load_score strip=True)"
            )

        bg = ImageColor.getrgb(palette["bg"])
        self._pages: list[Image.Image] = []
        self._dy: list[int] = []  # vertical shift applied to each page when centring
        for svg in score.pages:
            svg = _plain_unicode_glyphs(svg)
            ink = palette["ink"]  # strokes use currentColor, glyphs rely on the inherited fill
            svg = svg.replace('color="black"', f'color="{ink}" fill="{ink}"', 1)
            if scroll:  # the strip at its own size, as wide as the piece
                png = resvg_py.svg_to_bytes(svg_string=svg)
            else:
                png = resvg_py.svg_to_bytes(svg_string=svg, width=size[0], height=size[1])
            page = Image.open(io.BytesIO(bytes(png))).convert("RGBA")
            dy = 0
            if (center or scroll) and (box := page.getchannel("A").getbbox()):
                dy = round(size[1] / 2 - (box[1] + box[3]) / 2)  # middle of the ink -> middle
            canvas_size = (max(page.width, size[0]), size[1]) if scroll else size
            canvas = Image.new("RGBA", canvas_size, bg + (255,))
            canvas.alpha_composite(page, (0, dy))
            self._pages.append(canvas.convert("RGB"))
            self._dy.append(dy)
        self.viewport = None
        self._header = 0
        self._heads: list[tuple[float, Image.Image]] = []  # header image from each strip x on
        if scroll:
            keys = self.timeline.keys
            changes = key_changes(score.pages[0])
            self._header = max(
                [_header_width(score.pages[0], keys[0].x)]
                + [_header_width(v, keys[0].x) for _, v in changes]
            )
            if self._header:
                self._heads = [(0.0, self._pages[0].crop((0, 0, self._header, size[1])))]
                for x, variant in changes:  # a key that changes along the strip
                    self._heads.append((x, self._raster_head(variant, palette)))
            self.viewport = Viewport(
                [k.t for k in keys],
                [k.x for k in keys],
                strip_width=self._pages[0].width,
                view_width=size[0],
                mode=scroll,
                lead=self._header,
            )
            self._bg = np.array(ImageColor.getrgb(palette["bg"]), np.float32)

    def frame(
        self, score_time: float, *, audio_time: float | None = None, total: float | None = None
    ) -> Image.Image:
        key, x = self.timeline.at(score_time)
        layout = self.layouts[key.page]
        system = layout.systems[key.system]
        measure = layout.measures.get(key.measure_id)

        base = self._pages[key.page]
        if self.viewport is not None:  # the window onto the strip
            left = self.viewport.at(score_time)
            base = base.crop((left, 0, left + self.size[0], self.size[1]))
            if self._header and left > 0:
                base = self._with_header(base, left)
            x -= left
            if measure:
                measure = type(measure)(measure.system, measure.x0 - left, measure.x1 - left)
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

    def _raster_head(self, svg: str, palette: dict) -> Image.Image:
        """The header region of a variant of the strip, drawn like the strip itself."""
        svg = _plain_unicode_glyphs(svg)
        ink = palette["ink"]
        svg = svg.replace('color="black"', f'color="{ink}" fill="{ink}"', 1)
        page = Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_string=svg)))).convert("RGBA")
        bg = ImageColor.getrgb(palette["bg"])
        canvas = Image.new("RGBA", (self._header, self.size[1]), bg + (255,))
        canvas.alpha_composite(page.crop((0, 0, self._header, page.height)), (0, self._dy[0]))
        return canvas.convert("RGB")

    def _with_header(self, view: Image.Image, left: int) -> Image.Image:
        """Keep the clef and key signature at the left edge; the music fades out before them."""
        hw, fade_w = self._header, 60
        mix = min(left / fade_w, 1.0)
        out = np.array(view, np.float32)
        head_img = (
            self._heads[0][1] if self._heads else self._pages[0].crop((0, 0, hw, self.size[1]))
        )
        for x, img in self._heads:  # the key in force: the last change that passed under
            if x <= left + hw:
                head_img = img
        head = np.array(head_img, np.float32)
        zone = min(hw + fade_w, out.shape[1])
        keep = np.clip((np.arange(zone) - hw) / fade_w, 0, 1)[None, :, None]
        lines = head[:, -1:]  # the last column of the header: staff lines only
        out[:, :zone] = lines + (out[:, :zone] - lines) * (keep * mix + (1 - mix))
        out[:, :hw] = out[:, :hw] + (head - out[:, :hw]) * mix
        return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))


def _header_width(svg: str, first_note_x: float) -> int:
    """Width of the brace, clef and key signature at the start of a strip (0 if none)."""
    from .cinematic import _coverage, _header_svg, split_svg  # cinematic imports this module

    signs = _coverage(_header_svg(split_svg(svg)[0])[0], (round(first_note_x), 4000))
    cols = np.where(signs.max(axis=0) > 20)[0]
    return int(cols[-1]) + 14 if len(cols) else 0
