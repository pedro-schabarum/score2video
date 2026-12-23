"""Cinematic style: blurred artwork behind the score, notes that light up as they are played.

What you see, per frame:
  * the background art, blurred, darkened, with a vignette, a slow zoom and a little film grain;
  * staves, clefs and barlines at half opacity from the start;
  * each note appears at its attack with a warm glow that fades to ice white;
  * a soft golden light that travels along the staves with the music;
  * a crossfade between screens (one staff system per screen), and fades in and out;
  * title, subtitle and composer set in IM Fell English (SIL Open Font License, see fonts/).

The notes are not drawn one by one. Verovio's SVG is split into a *static* layer (staff lines,
clefs, key and time signatures, barlines) and an *ink* layer (everything else). Both are rasterised
once per screen; a frame only decides, column by column, how much of the ink layer has been
revealed, and how recently, from the time at which the cursor reaches that column.
"""

from __future__ import annotations

import copy
import dataclasses
import io
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
import resvg_py
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .frames import Timeline, _plain_unicode_glyphs
from .layout import PageLayout, key_changes, parse_page
from .score import Score
from .viewport import Viewport

SVG = "{http://www.w3.org/2000/svg}"
FONT_DIR = Path(__file__).parent / "fonts"

ICE = np.array((232, 238, 243), np.float32)  # settled notes, staves
WARM = np.array((255, 196, 120), np.float32)  # a note that has just sounded
HOT = np.array((255, 244, 214), np.float32)  # flash at the very start of a note (--glow > 1)
LIGHT = np.array((246, 232, 200), np.float32)  # golden light that follows the music

STATIC_CLASSES = {"clef", "keySig", "meterSig", "barLine", "grpSym", "mNum", "label", "labelAbbr"}
# rests are revealed on their own clock (their place in the timemap), not with the nearest note
REST_CLASSES = {"rest", "mRest", "multiRest"}
STRUCTURE_CLASSES = {"page-margin", "system", "measure", "staff", "layer"}
DROPPED_CLASSES = {"pgHead", "pgFoot"}

STAFF_OPACITY = 0.5
WIPE_AHEAD = 45  # pixels: the reveal edge runs this far to the right of the note position
POP_FADE = 0.09  # seconds a note takes to fade in with --reveal pop
POP_REACH = 40  # pixels left of a note's position that may belong to it (accidentals, chords)
WIPE_SOFT = 80  # pixels: width of the soft edge, so a note is never cut by a hard line
NOTE_SETTLE = 0.9  # seconds for the warm glow to decay
NOTE_LEFT = 34  # pixels left of a note's x position where its glyph (and accidental) starts
GLOW_STRENGTH = 0.6
BACKGROUND_MEAN = 30.0  # target mean level of the darkened background (0-255)
LIGHT_ALPHA = 0.17
LIGHT_SIGMA = 95.0
CROSSFADE = 0.6  # seconds between screens
HOLD_GAP = 1.2  # a gap this long between the last note of a screen and the next one is a hold
HOLD_CROSSFADE = 0.3  # seconds of the short crossfade used after a hold
ZOOM = 0.05  # background zoom over the whole piece
AHEAD = 0.3  # --ahead: opacity of a note that is about to sound, before it lights up
AHEAD_FADE = 0.5  # --ahead: seconds a coming note takes to fade in to that opacity
HEADER_FADE = 60  # scrolling: pixels over which the music fades out under the fixed clef
STACK_GAP = 0.035  # stack: space between systems, as a fraction of the frame height
STACK_FADE = ((0.13, 0.20), (0.84, 0.92))  # stack: the played system starts at 0.20 of the
# height (under the title); systems fade out between 0.84 and 0.92 (above the author)
FADE_IN, FADE_OUT = 1.5, 2.0


# ---------------------------------------------------------------- splitting the SVG


def _kind(el: ET.Element, parent: ET.Element) -> str:
    """'both', 'static', 'ink' or 'drop': in which layer(s) this element belongs."""
    tag = el.tag.replace(SVG, "")
    classes = set(el.get("class", "").split())
    if tag in {"defs", "style", "desc", "title", "svg"}:
        return "both"
    if classes & DROPPED_CLASSES:
        return "drop"
    if tag == "g" and classes & STRUCTURE_CLASSES:
        return "both"
    if tag == "g" and classes & STATIC_CLASSES:
        return "static"
    if tag == "g" and classes & REST_CLASSES:
        return "rest"
    if tag == "path" and "staff" in set(parent.get("class", "").split()):
        return "static"  # the five staff lines are direct children of the staff group
    return "ink"


def _prune(el: ET.Element, keep: set[str]) -> None:
    for child in list(el):
        kind = _kind(child, el)
        if kind == "both":
            if child.tag.replace(SVG, "") not in {"defs", "style", "desc", "title"}:
                _prune(child, keep)  # defs hold the glyph symbols for both layers: leave whole
        elif kind not in keep:
            el.remove(child)


def split_svg(svg: str, rests_apart: bool = False) -> tuple[str, ...]:
    """Split a Verovio page into (static layer, ink layer), both drawn in white; with
    `rests_apart`, (static, ink without rests, rests)."""
    svg = _plain_unicode_glyphs(svg).replace('color="black"', 'color="white" fill="white"', 1)
    root = ET.fromstring(svg)
    layers = [{"static"}, {"ink"}, {"rest"}] if rests_apart else [{"static"}, {"ink", "rest"}]
    out = []
    for keep in layers:
        layer = copy.deepcopy(root)
        _prune(layer, keep)
        out.append(ET.tostring(layer, encoding="unicode"))
    return tuple(out)


def _header_svg(static_svg: str) -> tuple[str, str]:
    """From the static layer: (brace, clef and key signature only; the same plus staff lines).
    This is what stays at the left edge while the score scrolls."""
    keep = {"clef", "keySig", "grpSym"}
    out = []
    for lines in (False, True):
        root = ET.fromstring(static_svg)
        for parent in list(root.iter()):
            for child in list(parent):
                classes = set(child.get("class", "").split())
                tag = child.tag.replace(SVG, "")
                if (
                    tag == "g"
                    and classes & STATIC_CLASSES
                    and not classes & keep
                    or not lines
                    and tag == "path"
                    and "staff" in parent.get("class", "").split()
                ):
                    parent.remove(child)
        out.append(ET.tostring(root, encoding="unicode"))
    return out[0], out[1]


def _coverage(svg: str, size: tuple[int, int]) -> np.ndarray:
    """Alpha of the SVG drawn at its own size, placed at the top left of a `size` canvas."""
    png = resvg_py.svg_to_bytes(svg_string=svg)
    alpha = np.array(Image.open(io.BytesIO(bytes(png))).convert("RGBA").getchannel("A"))
    out = np.zeros((size[1], size[0]), np.uint8)  # resvg may round the size by a pixel
    h, w = min(alpha.shape[0], size[1]), min(alpha.shape[1], size[0])
    out[:h, :w] = alpha[:h, :w]
    return out


def _shift_rows(a: np.ndarray, dy: int) -> np.ndarray:
    out = np.zeros_like(a)
    if dy >= 0:
        out[dy:] = a[: a.shape[0] - dy]
    else:
        out[:dy] = a[-dy:]
    return out


# ---------------------------------------------------------------- one screen


@dataclass
class _Screen:
    y0: int
    y1: int  # rows of the band that holds the system
    static: np.ndarray  # (h, W) uint8 coverage
    ink: np.ndarray
    halos: list  # (x, blurred ink of one note, attack time): the glow around each note
    t_cols: np.ndarray  # (W,) score time at which each column is revealed (wipe)
    t_pop: np.ndarray  # (W,) same for --reveal pop: boundaries sit in the gaps between notes
    key_x: np.ndarray  # cursor path: x ...
    key_t: np.ndarray  # ... against time
    taper: np.ndarray  # (h,) vertical falloff of the travelling light
    first_t: float
    dy: int = 0  # rows the engraving was moved down to centre it
    rests: list = field(default_factory=list)  # (x0, y0, rest glyph coverage, time) each
    static_a: np.ndarray | None = None  # staves at their opacity, uint8
    full_a: np.ndarray | None = None  # staves + all notes, uint8
    ice_img: np.ndarray | None = None  # solid ice-white band, uint8


def _build_screen(
    page: int,
    svg: str,
    layout: PageLayout,
    timeline: Timeline,
    size: tuple[int, int],
    centre: float,
    glow_gain: float = 1.0,
) -> _Screen:
    width, height = size
    static_svg, ink_svg, rest_svg = split_svg(svg, rests_apart=True)
    static, ink = _coverage(static_svg, size), _coverage(ink_svg, size)
    rest_ink = _coverage(rest_svg, size)

    rows = np.where(np.maximum(np.maximum(static, ink), rest_ink).max(axis=1) > 20)[0]
    dy = round(height * centre - (rows[0] + rows[-1]) / 2) if len(rows) else 0
    static, ink = _shift_rows(static, dy), _shift_rows(ink, dy)
    rest_ink = _shift_rows(rest_ink, dy)
    radius = max(height / 130, 4) * glow_gain**0.5  # blur of the glow around each note
    margin = int(radius * 3) + 2
    pad = max(24, margin + 4)  # room above and below the ink for its glow, so it is never cut
    y0 = max(int(rows[0] + dy) - pad, 0) if len(rows) else 0
    y1 = min(int(rows[-1] + dy) + pad, height) if len(rows) else height

    band_ink = ink[y0:y1]
    xs: list[float] = []
    ts: list[float] = []
    for key in timeline.keys:
        if key.page == page and (not xs or (key.x > xs[-1] + 0.5 and key.t > ts[-1])):
            xs.append(key.x)
            ts.append(key.t)
    # a note is revealed whole: every column from just left of its notehead gets its attack time
    edges = np.array(xs) - NOTE_LEFT
    idx = np.searchsorted(edges, np.arange(width), side="right") - 1
    t_cols = np.where(idx >= 0, np.array(ts)[np.maximum(idx, 0)], ts[0] - 10.0)
    # pop: cut between notes, at the emptiest column near the middle of each gap, so no note is split
    ink_per_col = band_ink.astype(np.float32).sum(axis=0)
    bounds = []
    for i, x in enumerate(xs):
        gap = x - xs[i - 1] if i else 10_000.0
        target = x - min(gap / 2, POP_REACH)
        lo, hi = max(int(target) - 14, 0), min(int(target) + 15, width)
        near = np.arange(lo, hi)
        score = ink_per_col[lo:hi] + 0.02 * np.abs(near - target)  # prefer empty, then close
        bounds.append(float(near[int(np.argmin(score))]) if hi > lo else target)
    bounds = np.maximum.accumulate(np.array(bounds))
    pidx = np.searchsorted(bounds, np.arange(width), side="right") - 1
    t_pop = np.where(pidx >= 0, np.array(ts)[np.maximum(pidx, 0)], ts[0] - 10.0)
    cuts = [0, *[int(b) for b in bounds[1:]], width]
    halos = []
    for i, t_i in enumerate(ts):
        c0, c1 = cuts[i], cuts[i + 1]
        if c1 <= c0:
            continue
        x0 = max(c0 - margin, 0)
        x1 = min(c1 + margin, width)
        crop = np.zeros((band_ink.shape[0], x1 - x0), np.uint8)
        crop[:, c0 - x0 : c1 - x0] = band_ink[:, c0:c1]
        if not crop.any():
            continue
        blurred = np.array(Image.fromarray(crop).filter(ImageFilter.GaussianBlur(radius=radius)))
        halos.append((x0, np.clip(blurred.astype(np.float32) * 2.2, 0, 255).astype(np.uint8), t_i))
    rests = _rest_glyphs(rest_ink[y0:y1], layout, timeline, xs, ts)
    h = y1 - y0
    return _Screen(
        y0=y0,
        y1=y1,
        static=static[y0:y1],
        ink=band_ink,
        halos=halos,
        t_cols=t_cols,
        t_pop=t_pop,
        key_x=np.array(xs),
        key_t=np.array(ts),
        taper=np.sin(np.linspace(0.0, np.pi, h)) ** 0.6,
        first_t=ts[0],
        dy=dy,
        rests=rests,
    )


def _rest_glyphs(band_rests: np.ndarray, layout: PageLayout, timeline: Timeline, xs, ts) -> list:
    """Each rest drawn on this band as (x0, y0, coverage crop, start time).

    The glyphs are found as connected blobs and matched, by x, to the rests the layout located;
    the time is that rest's own start in the timemap. A blob that matches no located rest takes
    the time of the note at its left, as before."""
    if not band_rests.any():
        return []
    located = sorted(
        (x, timeline.rest_times[rid])
        for rid, (x, *_rest) in layout.elements.items()
        if rid in timeline.rest_times
    )
    rx = np.array([x for x, _ in located])
    rt = np.array([t for _, t in located])
    count, labels, stats, _ = cv2.connectedComponentsWithStats(
        (band_rests > 20).astype(np.uint8), connectivity=8
    )
    out = []
    for k in range(1, count):
        x, y, w, h = (int(v) for v in stats[k, :4])
        mid = x + w / 2
        if len(rx):
            j = int(np.argmin(np.abs(rx - mid)))
            near = abs(rx[j] - mid) <= max(w, 40)
        else:
            near = False
        if near:
            t = float(rt[j])
        else:
            i = max(int(np.searchsorted(xs, mid)) - 1, 0)
            t = float(ts[i]) if len(ts) else 0.0
        crop = np.where(labels[y : y + h, x : x + w] == k, band_rests[y : y + h, x : x + w], 0)
        out.append((x, y, crop.astype(np.uint8), t))
    return out


# ---------------------------------------------------------------- background and text


def procedural_background(size: tuple[int, int], seed: int = 7) -> Image.Image:
    """A dark, slightly warm, smoky backdrop for when no artwork is given."""
    rng = np.random.default_rng(seed)
    w, h = size
    noise = np.zeros((h, w), np.float32)
    for scale, weight in ((8, 0.55), (24, 0.3), (64, 0.15)):
        small = rng.random((h // scale + 2, w // scale + 2)).astype(np.float32)
        noise += (
            weight
            * np.array(
                Image.fromarray((small * 255).astype(np.uint8)).resize((w, h), Image.BICUBIC),
                np.float32,
            )
            / 255
        )
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    radial = 1 - np.clip(np.hypot((xx - w / 2) / (w / 2), (yy - h * 0.6) / (h / 2)), 0, 1.4) / 1.4
    level = np.clip(0.25 + 0.55 * radial * (0.5 + noise), 0, 1)
    rgb = np.stack([level * 0.9, level * 0.62, level * 0.5], axis=-1)
    return Image.fromarray((rgb * 255).astype(np.uint8))


def _prepare_background(art: Image.Image | None, size: tuple[int, int]) -> Image.Image:
    """Cover-fit, blur, darken to ~30% and add a vignette."""
    w, h = size
    art = (art or procedural_background(size)).convert("RGB")
    scale = max(w / art.width, h / art.height)
    art = art.resize((round(art.width * scale), round(art.height * scale)), Image.LANCZOS)
    left, top = (art.width - w) // 2, (art.height - h) // 2
    art = art.crop((left, top, left + w, top + h))
    art = art.filter(ImageFilter.GaussianBlur(radius=h / 110))
    pixels = np.array(art, np.float32) * 0.30
    # art that is already dark would vanish at 30%: lift it until it reads (mean level ~30/255)
    pixels *= float(np.clip(BACKGROUND_MEAN / max(pixels.mean(), 1.0), 1.0, 3.5))
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    dist = np.hypot((xx - w / 2) / (w / 2), (yy - h / 2) / (h / 2))
    vignette = 1.0 - 0.65 * np.clip((dist - 0.35) / 0.95, 0, 1) ** 1.6
    return Image.fromarray(np.clip(pixels * vignette[..., None], 0, 255).astype(np.uint8))


# (title, subtitle, author) as (font size, baseline, alpha) in units of the frame height:
# on the opening card, and in place around the score.
CARD = ((0.13, 0.5, 245), (0.048, 0.585, 200), (0.034, 0.73, 215))
FRAME = ((0.075, 0.115, 240), (0.036, 0.17, 190), (0.03, 0.955, 200))
CARD_SPACING, FRAME_SPACING = 0.01, 0.006  # letter spacing of the author line


def _text_layer(
    size: tuple[int, int], title: str, subtitle: str, author: str, k: float = 1.0
) -> tuple[slice, np.ndarray, np.ndarray] | None:
    """Premade title block: (rows, rgb, alpha) covering only the rows that hold text.
    `k` goes from 0 (large and centred, the opening card) to 1 (in place around the score); in
    between, each line is part of the way there, so the text can glide into position."""
    w, h = size
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    shadow = Image.new("RGBA", size, (0, 0, 0, 0))

    def mix(a, b):
        return a + (b - a) * k

    def draw_centered(text, font, y, alpha, spacing=0.0):
        room = 0.88 * w  # a long title (or a narrow, vertical frame) gets smaller type
        natural = sum(font.getlength(c) + spacing for c in text) - spacing
        if natural > room:
            font = font.font_variant(size=max(round(font.size * room / natural), 1))
            spacing *= room / natural
        for target, fill in ((shadow, (0, 0, 0, 200)), (layer, (*map(int, ICE), alpha))):
            d = ImageDraw.Draw(target)
            widths = [font.getlength(c) + spacing for c in text]
            x = (w - sum(widths) + spacing) / 2
            for ch, adv in zip(text, widths):
                d.text((x, y), ch, font=font, fill=fill, anchor="ls")
                x += adv

    def font(name, size_px):
        return ImageFont.truetype(str(FONT_DIR / name), max(round(size_px), 1))

    def place(row):
        (fs0, y0, a0), (fs1, y1, a1) = CARD[row], FRAME[row]
        return mix(fs0, fs1) * h, mix(y0, y1) * h, int(mix(a0, a1))

    if title:
        fs, y, alpha = place(0)
        draw_centered(title, font("IMFellEnglish-Regular.ttf", fs), y, alpha)
    if subtitle:
        fs, y, alpha = place(1)
        draw_centered(subtitle, font("IMFellEnglish-Italic.ttf", fs), y, alpha)
    rule = 1 - min(k * 3, 1)  # the thin rule of the card is gone before the text has arrived
    if (title or subtitle) and author and rule > 0:
        ImageDraw.Draw(layer).line(
            [(w / 2 - h * 0.09, h * 0.65), (w / 2 + h * 0.09, h * 0.65)],
            fill=(*map(int, ICE), int(110 * rule)),
            width=max(round(h / 700), 1),
        )
    if author:
        fs, y, alpha = place(2)
        draw_centered(
            author.upper(),
            font("IMFellEnglishSC-Regular.ttf", fs),
            y,
            alpha,
            spacing=mix(CARD_SPACING, FRAME_SPACING) * h,
        )
    if not (title or subtitle or author):
        return None
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=h / 160))
    layer = Image.alpha_composite(shadow, layer)
    data = np.array(layer)
    rows = np.where(data[..., 3].max(axis=1) > 0)[0]
    sl = slice(int(rows[0]), int(rows[-1]) + 1)
    return sl, data[sl, :, :3].astype(np.float32), data[sl, :, 3:].astype(np.float32) / 255


def _credits_layer(size: tuple[int, int], lines: list[str]):
    """The credit lines of the closing card, centred under the author."""
    if not lines:
        return None
    w, h = size
    layer = Image.new("RGBA", size, (0, 0, 0, 0))
    shadow = Image.new("RGBA", size, (0, 0, 0, 0))
    font = ImageFont.truetype(str(FONT_DIR / "IMFellEnglish-Italic.ttf"), round(h * 0.034))
    for i, line in enumerate(lines):
        y = h * (0.815 + 0.055 * i)
        for target, fill in ((shadow, (0, 0, 0, 200)), (layer, (*map(int, ICE), 195))):
            ImageDraw.Draw(target).text((w / 2, y), line, font=font, fill=fill, anchor="ms")
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=h / 160))
    data = np.array(Image.alpha_composite(shadow, layer))
    rows = np.where(data[..., 3].max(axis=1) > 0)[0]
    sl = slice(int(rows[0]), int(rows[-1]) + 1)
    return sl, data[sl, :, :3].astype(np.float32), data[sl, :, 3:].astype(np.float32) / 255


def _premultiplied(text):
    """(rows, keep, add) as uint8 so that region * keep/255 + add draws the text with saturation."""
    if not text:
        return None
    rows, rgb, alpha = text
    keep = np.rint(255 * (1 - alpha)).astype(np.uint8)
    return rows, np.repeat(keep, 3, axis=2), np.clip(np.rint(rgb * alpha), 0, 255).astype(np.uint8)


# ---------------------------------------------------------------- the renderer


class CinematicRenderer:
    """Same interface as `FrameRenderer`: `frame(score_time, audio_time=..., total=...)`."""

    def __init__(
        self,
        score: Score,
        *,
        size: tuple[int, int] = (1920, 1080),
        background: Image.Image | None = None,
        title: str = "",
        subtitle: str = "",
        author: str = "",
        centre: float = 0.53,
        glow: float = 1.0,
        reveal: str = "wipe",
        intro: float = 0.0,
        outro: float = 0.0,
        credits: tuple[str, ...] = (),
        scroll: str | None = None,
        ahead: float = 0.0,
    ) -> None:
        """`ahead`: seconds (score time) before its attack that a note fades in, dimmed, so the
        eye can see it coming; 0 keeps notes hidden until they sound."""
        if reveal not in {"wipe", "pop"}:
            raise ValueError("reveal must be 'wipe' or 'pop'")
        self.reveal = reveal
        self.size = size
        self.glow = max(glow, 0.0)  # 1 = default; 2 or more makes each note flash as it appears
        self.settle = NOTE_SETTLE * max(1 + 0.4 * (self.glow - 1), 0.4)
        layouts = [parse_page(svg) for svg in score.pages]
        if any(len(layout.systems) != 1 for layout in layouts):
            raise ValueError("the cinematic style needs one staff system per screen")
        self.stack = scroll == "stack"
        if self.stack:
            scroll = None  # systems keep their own bands; they are only drawn stacked
        if scroll and len(layouts) != 1:
            raise ValueError(
                "scrolling needs the score engraved as one strip (load_score strip=True)"
            )
        self.timeline = Timeline(score, layouts)
        band = (max(layouts[0].width, size[0]), size[1]) if scroll else size
        self.screens = [
            _build_screen(i, svg, layouts[i], self.timeline, band, centre, glow)
            for i, svg in enumerate(score.pages)
        ]
        self.viewport = None
        self._header = None
        self._headers: list[
            tuple[float, np.ndarray]
        ] = []  # (strip x from which it applies, header)
        if scroll:
            s0 = self.screens[0]
            self._header = self._build_header(score.pages[0], s0, band)
            if self._header is not None:
                # a key that changes along the strip: the fixed header changes with it
                variants = [(0.0, self._header)]
                for x, svg in key_changes(score.pages[0]):
                    h = self._build_header(svg, s0, band)
                    if h is not None:
                        variants.append((x, h))
                hw = max(h.shape[1] for _, h in variants)
                self._headers = [
                    (x, np.pad(h, ((0, 0), (0, hw - h.shape[1])), mode="edge")) for x, h in variants
                ]
                self._header = self._headers[0][1]
            self.viewport = Viewport(
                s0.key_t,
                s0.key_x,
                strip_width=band[0],
                view_width=size[0],
                mode=scroll,
                lead=self._header.shape[1] if self._header is not None else 0,
            )
        self._background = _prepare_background(background, size)
        self._text = _premultiplied(_text_layer(size, title, subtitle, author))
        self.to_audio = None  # optional: score time to audio time, so swaps follow the recording
        self.intro = max(intro, 0.0)
        self.outro = max(outro, 0.0)
        self._words = (size, title, subtitle, author)
        self._credits = _premultiplied(_credits_layer(size, list(credits))) if outro > 0 else None
        self._card = (
            _premultiplied(_text_layer(size, title, subtitle, author, k=0.0))
            if self.intro > 0 or self.outro > 0
            else None
        )
        for sc in self.screens:
            sc.static_a = np.rint(sc.static * STAFF_OPACITY).astype(np.uint8)
            sc.full_a = np.maximum(sc.static_a, sc.ink)
            sc.ice_img = np.empty((sc.y1 - sc.y0, size[0], 3), np.uint8)
            sc.ice_img[:] = ICE.astype(np.uint8)
        self.ahead = max(ahead, 0.0)
        if self.stack:
            self._setup_stack()
        self._bg_np = np.array(self._background)
        rng = np.random.default_rng(3)
        self._grain = []  # (add, subtract) pairs of uint8 noise, applied with saturation
        for _ in range(4):
            noise = np.rint(rng.normal(0, 2.2, (size[1], size[0]))).astype(np.int16)
            plus = np.repeat(np.clip(noise, 0, 255).astype(np.uint8)[..., None], 3, axis=2)
            minus = np.repeat(np.clip(-noise, 0, 255).astype(np.uint8)[..., None], 3, axis=2)
            self._grain.append((plus, minus))
        self._tick = 0

    # -- pieces of a frame

    def _zoomed_background(self, progress: float) -> np.ndarray:
        w, h = self.size
        z = 1 + ZOOM * min(max(progress, 0.0), 1.0)
        matrix = np.array([[z, 0, (1 - z) * w / 2], [0, z, (1 - z) * h / 2]], np.float32)
        return cv2.warpAffine(self._bg_np, matrix, (w, h), flags=cv2.INTER_LINEAR)

    @staticmethod
    def _add_float(band: np.ndarray, x0: int, x1: int, fn) -> None:
        """Apply `fn` (float32 piece in, float32 out) to the columns x0:x1 of a uint8 band."""
        if x1 > x0:
            piece = band[:, x0:x1].astype(np.float32)
            band[:, x0:x1] = np.clip(fn(piece), 0, 255).astype(np.uint8)

    def _screen_on(self, bg: np.ndarray, index: int, t: float) -> np.ndarray:
        """The background with screen `index` drawn at score time `t`."""
        s = self.screens[index]
        if self.viewport is not None:
            s = self._window(s, t)
        out = bg.copy()
        out[s.y0 : s.y1] = self._band(bg[s.y0 : s.y1], s, t)
        return out

    def _band(self, bg_rows: np.ndarray, s: _Screen, t: float, light: float = 1.0) -> np.ndarray:
        """The rows of screen `s` drawn over `bg_rows` (its band of the background) at score
        time `t`. `light` scales the travelling light (0 for a system the music is not on)."""
        width = self.size[0]
        pop = self.reveal == "pop"
        tc = s.t_pop if pop else s.t_cols
        edge = float(np.interp(t, s.key_t, s.key_x)) + WIPE_AHEAD
        settled = int(np.searchsorted(tc, t - self.settle, side="right"))
        shown = int(np.searchsorted(tc, t, side="right"))
        if not pop and t >= s.key_t[0]:  # the wipe runs only once the music is on this system
            shown = max(shown, min(int(edge) + 1, width))
        settled = min(settled, shown)

        # staves everywhere, and the notes that have settled, in one saturating uint8 blend
        alpha = s.static_a.copy()
        alpha[:, :settled] = s.full_a[:, :settled]
        if self.ahead > 0:  # notes about to sound fade in, dimmed, before they light up
            soon = int(np.searchsorted(tc, t + self.ahead, side="right"))
            if soon > shown:
                level = np.clip((t - (tc[shown:soon] - self.ahead)) / AHEAD_FADE, 0, 1) * AHEAD
                dim = np.rint(s.ink[:, shown:soon] * level[None, :]).astype(np.uint8)
                np.maximum(alpha[:, shown:soon], dim, out=alpha[:, shown:soon])
        alpha3 = cv2.merge([alpha, alpha, alpha])
        band = cv2.add(
            cv2.multiply(bg_rows, cv2.bitwise_not(alpha3), scale=1 / 255),
            cv2.multiply(s.ice_img, alpha3, scale=1 / 255),
        )

        if shown > settled:  # the notes that are appearing now, with their warm colour
            cols = np.arange(settled, shown)
            age = t - tc[settled:shown]
            if pop:
                appear = np.clip(age / POP_FADE, 0, 1)  # the whole note, all at once
            else:
                appear = np.clip((edge - cols) / WIPE_SOFT, 0, 1)  # soft wipe, left to right
            warmth = np.clip(1 - age / self.settle, 0, 1) ** 1.5
            colour = ICE + (WARM - ICE) * warmth[:, None]
            if self.glow > 1:  # a white-hot flash in the first instants of the note
                flash = np.clip(1 - age / 0.22, 0, 1) ** 2 * min(self.glow - 1, 1)
                colour = colour + (HOT - colour) * flash[:, None]
            cover = s.ink[:, settled:shown].astype(np.float32) / 255 * appear
            self._add_float(
                band, settled, shown, lambda seg: seg + (colour[None] - seg) * cover[..., None]
            )

        # rests: each appears whole at its own start, warm at first like a note, then settles
        for rx, ry, crop, rt in s.rests:
            age = t - rt
            if age < 0:
                if self.ahead > 0 and age > -self.ahead:  # coming soon, dimmed like the notes
                    level = np.clip((age + self.ahead) / AHEAD_FADE, 0, 1) * AHEAD
                    colour, cover_k = ICE, level
                else:
                    continue
            else:
                cover_k = min(age / POP_FADE, 1.0)
                warmth = max(1 - age / self.settle, 0.0) ** 1.5
                colour = ICE + (WARM - ICE) * warmth
            h, w = crop.shape
            x1r = min(rx + w, width)
            cover = crop[:, : x1r - rx].astype(np.float32) / 255 * cover_k
            seg = band[ry : ry + h, rx:x1r].astype(np.float32)
            band[ry : ry + h, rx:x1r] = np.clip(
                seg + (colour[None, None] - seg) * cover[..., None], 0, 255
            ).astype(np.uint8)

        # halos: one per note, drawn whole over everything (never cut by the reveal)
        for gx, garr, gt in s.halos:
            age = t - gt
            if age < 0 or age >= self.settle:
                continue
            level = (1 - age / self.settle) ** 1.5 * min(age / POP_FADE, 1.0)
            x1h = min(gx + garr.shape[1], width)
            gain = level * GLOW_STRENGTH * self.glow
            self._add_float(
                band,
                gx,
                x1h,
                lambda seg, g=garr, w=x1h - gx, k=gain: (
                    seg + (g[:, :w].astype(np.float32) / 255 * k)[..., None] * WARM
                ),
            )

        x = float(np.interp(t, s.key_t, s.key_x))
        x0, x1 = max(int(x - 3 * LIGHT_SIGMA), 0), min(int(x + 3 * LIGHT_SIGMA), width)
        if x1 > x0 and light > 0:
            profile = np.exp(-(((np.arange(x0, x1) - x) / LIGHT_SIGMA) ** 2)) * LIGHT_ALPHA * light
            weight = (s.taper[:, None] * profile[None, :])[..., None]
            self._add_float(band, x0, x1, lambda seg: seg + (LIGHT - seg) * weight)
        return band

    @staticmethod
    def _build_header(svg: str, s: _Screen, band: tuple[int, int]) -> np.ndarray | None:
        """Brace, clef and key signature with their staff lines, uint8 at staff opacity: what
        stays at the left edge while the strip scrolls. None if the piece has none of them."""
        signs_svg, header_svg = _header_svg(split_svg(svg)[0])
        signs = _shift_rows(_coverage(signs_svg, band), s.dy)[s.y0 : s.y1]
        cols = np.where(signs[:, : int(s.key_x[0])].max(axis=0) > 20)[0]
        if not len(cols):
            return None
        width = int(cols[-1]) + 14
        full = _shift_rows(_coverage(header_svg, band), s.dy)[s.y0 : s.y1, :width]
        return np.rint(full * STAFF_OPACITY).astype(np.uint8)

    def _window(self, s: _Screen, t: float) -> _Screen:
        """The part of the strip that is on screen at score time `t`, as a screen of its own."""
        w = self.size[0]
        left = self.viewport.at(t)
        cols = slice(left, left + w)
        halos = []
        for gx, garr, gt in s.halos:
            if not 0 <= t - gt < self.settle:
                continue
            lo, hi = max(gx, left), min(gx + garr.shape[1], left + w)
            if hi > lo:
                halos.append((lo - left, garr[:, lo - gx : hi - gx], gt))
        ink, static_a, full_a = s.ink[:, cols], s.static_a[:, cols], s.full_a[:, cols]
        header = self._header
        if header is not None:  # the key in force: the last change that has passed under it
            for x, h in self._headers:
                if x <= left + header.shape[1]:
                    header = h
        if header is not None and left > 0:
            # the clef and key signature stay at the left edge; the music fades out just
            # before reaching them. `mix` brings this in over the first pixels of scrolling.
            hw = header.shape[1]
            zone = min(hw + HEADER_FADE, w)
            mix = min(left / HEADER_FADE, 1.0)
            fade = np.clip((np.arange(zone) - hw) / HEADER_FADE, 0, 1) * mix + (1 - mix)
            faded_halos = []  # the glow of notes that pass under the clef fades with them
            for gx, g, gt in halos:
                if gx < zone:
                    factor = np.ones(g.shape[1], np.float32)
                    n = min(zone - gx, g.shape[1])
                    factor[:n] = fade[gx : gx + n]
                    g = np.rint(g * factor[None, :]).astype(np.uint8)
                faded_halos.append((gx, g, gt))
            halos = faded_halos
            ink, static_a, full_a = ink.copy(), static_a.copy(), full_a.copy()
            for layer in (ink, static_a, full_a):
                layer[:, :zone] = np.rint(layer[:, :zone] * fade).astype(np.uint8)
                if layer is not ink:
                    np.maximum(
                        layer[:, :hw], np.rint(header * mix).astype(np.uint8), out=layer[:, :hw]
                    )
                    lines = header[:, -1:]  # staff lines only: they run on through the fade
                    np.maximum(layer[:, hw:zone], lines, out=layer[:, hw:zone])
        return dataclasses.replace(
            s,
            ink=ink,
            halos=halos,
            t_cols=s.t_cols[cols],
            t_pop=s.t_pop[cols],
            key_x=s.key_x - left,
            static_a=static_a,
            full_a=full_a,
        )

    # -- stacked systems (teleprompter)

    def _setup_stack(self) -> None:
        h = self.size[1]
        gap = STACK_GAP * h
        self._ink_rows = []  # (top, bottom) of the ink inside each band
        for sc in self.screens:
            rows = np.where(np.maximum(sc.static, sc.ink).max(axis=1) > 20)[0]
            span = (int(rows[0]), int(rows[-1])) if len(rows) else (0, sc.y1 - sc.y0)
            self._ink_rows.append(span)
        # where each system's ink starts, in a tall column with every system under the previous
        heights = [bottom - top for top, bottom in self._ink_rows]
        self._tops = np.concatenate([[0.0], np.cumsum(np.array(heights) + gap)])[:-1]
        self._pad = max(sc.y1 - sc.y0 for sc in self.screens) + int(max(heights) + gap)
        # the system being played starts just under the title; the music that has been played
        # fades out above it, the next systems fill the frame below and fade out over the author
        self._read_top = STACK_FADE[0][1] * h
        a, b = round(self._read_top - 0.07 * h), round(self._read_top - 0.01 * h)
        c, d = (round(x * h) for x in STACK_FADE[1])
        ramp_in = np.linspace(0, 1, b - a, dtype=np.float32) ** 1.5
        ramp_out = np.linspace(1, 0, d - c, dtype=np.float32) ** 1.5
        self._fades = ((0, a, None), (a, b, ramp_in), (c, d, ramp_out), (d, h, None))

    def _stack_frame(self, bg: np.ndarray, score_time: float, audio_time: float) -> np.ndarray:
        """Several systems one under the other; the stack moves up (eased) as the music goes
        on to the next system, which is timed like a page swap (it waits for held notes)."""
        h = self.size[1]
        first, second, mix = self._which_screens(score_time, audio_time)
        pos = first + (mix * mix * (3 - 2 * mix) if second != first else 0.0)
        scroll = float(np.interp(pos, np.arange(len(self._tops)), self._tops))
        key, _ = self.timeline.at(score_time)
        pad = self._pad
        canvas = cv2.copyMakeBorder(bg, pad, pad, 0, 0, cv2.BORDER_CONSTANT)
        for k, sc in enumerate(self.screens):
            if k < first:
                continue  # played systems are gone; the one being left fades out as it moves up
            ink_top = self._read_top + self._tops[k] - scroll
            r0 = round(ink_top) - self._ink_rows[k][0] + pad
            r1 = r0 + (sc.y1 - sc.y0)
            if r0 < 0 or r1 > canvas.shape[0]:
                continue  # well off screen
            light = 1.0 if k == key.page else 0.0
            band = self._band(canvas[r0:r1], sc, score_time, light)
            if k == first and second != first:
                band = cv2.addWeighted(canvas[r0:r1], pos - first, band, 1 - (pos - first), 0)
            canvas[r0:r1] = band
        out = canvas[pad : pad + h]
        for a, b, ramp in self._fades:
            if ramp is None:
                out[a:b] = bg[a:b]
            else:
                mixed = bg[a:b] + (out[a:b].astype(np.float32) - bg[a:b]) * ramp[:, None, None]
                out[a:b] = np.clip(mixed, 0, 255).astype(np.uint8)
        return out

    def _audio_at(self, score_time: float) -> float:
        return self.to_audio(score_time) if self.to_audio else score_time

    def _crossfade_window(self, nxt: int) -> tuple[float, float]:
        """When the screen `nxt` replaces the one before it, as (start, end) in audio time.

        Normally the swap is centred on the first note of the new screen. After a long gap (a
        held chord, a fermata, a breath) the old notes are still sounding until that attack, so
        the swap is short and ends with the attack: the new screen is already there when its
        first note lights up, and the held chord is not dimmed long before the sound ends."""
        start = self._audio_at(self.screens[nxt].first_t)
        gap = start - self._audio_at(float(self.screens[nxt - 1].key_t[-1]))
        if gap > HOLD_GAP:
            return start - HOLD_CROSSFADE * 0.85, start + HOLD_CROSSFADE * 0.15
        return start - CROSSFADE / 2, start + CROSSFADE / 2

    def _which_screens(self, score_time: float, audio_time: float) -> tuple[int, int, float]:
        """(screen shown, screen fading in, how far the crossfade is, 0 to 1)."""
        key, _ = self.timeline.at(score_time)
        for nxt in range(1, len(self.screens)):
            begin, finish = self._crossfade_window(nxt)
            if begin <= audio_time <= finish:
                return nxt - 1, nxt, (audio_time - begin) / (finish - begin)
        return key.page, key.page, 0.0

    def _card_frame(self, bg: np.ndarray) -> np.ndarray:
        out = bg.copy()
        if self._card:
            rows, keep, add = self._card
            out[rows] = cv2.add(cv2.multiply(out[rows], keep, scale=1 / 255), add)
        return out

    def _score_frame(
        self, bg: np.ndarray, score_time: float, audio_time: float, text: bool = True
    ) -> np.ndarray:
        if self.stack:
            out = self._stack_frame(bg, score_time, audio_time)
            if text and self._text:
                self._draw_text(out, self._text)
            return out
        first, second, mix = self._which_screens(score_time, audio_time)
        out = self._screen_on(bg, first, score_time)
        if second != first:
            other = self._screen_on(bg, second, score_time)
            out = cv2.addWeighted(out, 1 - mix, other, mix, 0)
        if text and self._text:
            self._draw_text(out, self._text)
        return out

    def _glide(
        self, bg: np.ndarray, weight: float, score_time: float, audio_time: float
    ) -> np.ndarray:
        """Card and score traded: `weight` 0 is the card, 1 the score; the title is in transit."""
        out = cv2.addWeighted(
            bg, 1 - weight, self._score_frame(bg, score_time, audio_time, text=False), weight, 0
        )
        glide = weight * weight * (3 - 2 * weight)  # ease in and out
        self._draw_text(out, _premultiplied(_text_layer(*self._words, k=glide)))
        return out

    @staticmethod
    def _draw_text(out: np.ndarray, text) -> None:
        if not text:  # no title, subtitle or author to show
            return
        rows, keep, add = text
        out[rows] = cv2.add(cv2.multiply(out[rows], keep, scale=1 / 255), add)

    def frame(
        self, score_time: float, *, audio_time: float | None = None, total: float | None = None
    ) -> Image.Image:
        """`audio_time` counts from the start of the music; the opening card, if any, comes
        before it (negative `audio_time`). `total` is the length of the music."""
        audio_time = score_time if audio_time is None else audio_time
        video_time = audio_time + self.intro
        end = (total or 0.0) + self.outro  # end of the video, in audio time
        progress = video_time / (end + self.intro) if total else 0.0
        bg = self._zoomed_background(progress)

        # the opening and closing cards trade places with the score over `cross` seconds: the
        # title glides between its place around the score and the middle of the frame
        cross = min(1.5, self.intro / 2) if self.intro else 1.5
        cross_out = min(1.5, self.outro / 2) if self.outro else 1.5
        closing = bool(self.outro and total)
        if self.intro and audio_time <= -cross:
            out = self._card_frame(bg)
        elif self.intro and audio_time < 0:
            weight = (audio_time + cross) / cross
            out = self._glide(bg, weight, score_time, audio_time)
        elif closing and audio_time >= total:
            out = self._card_frame(bg)
            if self._credits:
                shown = np.clip((audio_time - total - 0.4) / 1.2, 0.0, 1.0)
                if shown > 0:
                    rows = self._credits[0]
                    drawn = out.copy()
                    self._draw_text(drawn, self._credits)
                    out[rows] = cv2.addWeighted(out[rows], 1 - shown, drawn[rows], shown, 0)
        elif closing and audio_time > total - cross_out:
            out = self._glide(bg, (total - audio_time) / cross_out, score_time, audio_time)
        else:
            out = self._score_frame(bg, score_time, audio_time)

        self._tick += 1
        plus, minus = self._grain[self._tick % len(self._grain)]
        out = cv2.subtract(cv2.add(out, plus), minus)

        fade = min(video_time / FADE_IN, 1.0)
        if total:
            fade = min(fade, max((end - audio_time) / FADE_OUT, 0.0))
        if fade < 1.0:
            out = cv2.convertScaleAbs(out, alpha=max(fade, 0.0))
        return Image.fromarray(out)
