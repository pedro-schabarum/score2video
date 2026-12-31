"""Python API: what the command line does, as functions a program can call.

The command line is a thin layer over these. A program (a web worker, a notebook) calls them
with paths and plain options, gets results back as objects, can follow the work with
`progress(stage, fraction)` and can stop a render with `cancel()`. Nothing here prints:
messages for the person go to `log`, when one is given.

    from score2video import api

    result = api.sync("piece.musicxml", "piece.mp3")
    data = api.report_data(api.load_score("piece.musicxml"), result)
    api.render("piece.musicxml", "piece.mp4", audio="piece.mp3", anchors=result.anchors,
               options=api.RenderOptions(style="cinematic", title="Piece"))
"""

from __future__ import annotations

import math
import multiprocessing
import os
import time
from bisect import bisect_left
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import cv2
from PIL import Image

from .autolayout import choose_layout
from .autosync import SyncResult, suggest_anchors
from .cinematic import CinematicRenderer
from .encode import encode, probe_duration, require_ffmpeg
from .frames import THEMES, FrameRenderer
from .layout import parse_page
from .report import render_report_html, report_data
from .score import Score, load_score, timemap_warning
from .sync import (
    Anchor,
    TimeWarp,
    _attack_times,
    anchors_from_json,
    anchors_to_json,
    build_warp,
    validate_anchors,
)

__all__ = [
    "Anchor",
    "Cancelled",
    "ReduceResult",
    "RenderOptions",
    "RenderResult",
    "ScoreInfo",
    "SyncResult",
    "anchors_from_json",
    "anchors_to_json",
    "info",
    "load_score",
    "note_times",
    "preview",
    "reduce",
    "render",
    "render_report_html",
    "report_data",
    "score_map",
    "sync",
    "timemap_warning",
    "validate_anchors",
]

Progress = Callable[[str, float], None]  # (stage, fraction from 0 to 1)
Log = Callable[[str], None]

CHUNK = 6  # frames a worker returns at once
AHEAD = 2  # chunks queued per worker process, at most
DRAIN_SECONDS = 30.0  # wait this long for the chunks in flight when a render stops
FIT_HEIGHT = 0.66  # cinematic: tallest system, as a share of the frame (title above, author below)
LAYOUTS = ("pages", "scroll", "slide", "stack")
STYLES = ("plain", "cinematic")
REVEALS = ("wipe", "pop")


class Cancelled(Exception):
    """The render was stopped by its `cancel` callback; no video was left behind."""


def _quiet(_: str) -> None:
    pass


def _no_progress(stage: str, fraction: float) -> None:
    pass


def _score(score: str | Path | Score) -> Score:
    return score if isinstance(score, Score) else load_score(score)


# --- info and sync ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScoreInfo:
    pages: int
    measures: int
    duration: float  # seconds, at the tempo written in the score
    timemap_warning: str | None  # set when Verovio did not import the score cleanly


def info(score: str | Path | Score) -> ScoreInfo:
    s = _score(score)
    return ScoreInfo(len(s.pages), len(s.measure_ids), s.duration, timemap_warning(s))


def sync(
    score: str | Path | Score,
    audio: str | Path,
    *,
    tolerance: float = 0.03,
    progress: Progress | None = None,
) -> SyncResult:
    """Anchors that make the score follow the recording (the `sync` command).
    `report_data(score, result)` gives what the report page shows."""
    return suggest_anchors(_score(score), audio, tolerance=tolerance, progress=progress)


def note_times(
    score: Score,
    anchors: list[Anchor] | None = None,
    *,
    audio_duration: float | None = None,
    offset: float = 0.0,
    fit: bool = False,
) -> dict[str, float]:
    """Audio time (seconds) at which each element of the score starts: notes, rests and
    measures, by the ids used in `score.pages`. With the recording playing, a page can light
    each note when its time comes. Ids come from a checksum of the file, so a page engraved in
    another process from the same file has the same ones."""
    warp = build_warp(score, audio_duration=audio_duration, offset=offset, fit=fit, anchors=anchors)
    times: dict[str, float] = {}
    for event in score.events:
        t = warp.to_audio(event.t)
        if event.measure_id:
            times.setdefault(event.measure_id, t)
        for el in event.on:
            times.setdefault(el, t)
    for rest, t in score.rest_times.items():
        times.setdefault(rest, warp.to_audio(t))
    return times


SCORE_MAP_VERSION = 1


def score_map(score: Score) -> dict:
    """What a page needs to place anchors on the engraved score and follow them live, as plain
    JSON-ready data (the ids are those of `score.pages`):

    - `attacks`: score time (s) of each attack, per measure in playback order. An anchor
      `{"measure": m, "note": n}` pins `attacks[m - 1][n - 1]`; the end pins `duration`.
    - `elements`: score time of every note, rest and measure.
    - `attack_of`: the `[measure, note]` each note starts at, for clicking a note.

    `note_times` is this warped: the audio time of an element is the piecewise-linear
    interpolation of its score time through the anchors (sorted by score time), extending the
    nearest segment outside them, with a single anchor shifting everything by its offset. A
    page can redo it at once while an anchor is dragged. Repeated passages give their elements
    the first pass only, as `note_times` does."""
    attacks = _attack_times(score)
    elements: dict[str, float] = {}
    attack_of: dict[str, list[int]] = {}
    measure = 0
    for event in score.events:
        if event.measure_id:
            measure += 1
            elements.setdefault(event.measure_id, event.t)
        if not event.on or measure == 0:
            continue
        times = attacks[measure - 1]
        note = bisect_left(times, event.t) + 1  # every attack of the measure is in `times`
        for el in event.on:
            elements.setdefault(el, event.t)
            attack_of.setdefault(el, [measure, note])
    for rest, t in score.rest_times.items():
        elements.setdefault(rest, t)
    return {
        "version": SCORE_MAP_VERSION,
        "duration": float(score.duration),
        "attacks": [[float(t) for t in ts] for ts in attacks],
        "measure_ids": list(score.measure_ids),
        "elements": {k: float(v) for k, v in elements.items()},
        "attack_of": attack_of,
    }


# --- render ----------------------------------------------------------------------------------


@dataclass
class RenderOptions:
    """The options of the `render` command (see `score2video render --help`); `None` means the
    same default as there."""

    size: tuple[int, int] = (1920, 1080)
    fps: int = 30
    jobs: int = 0  # processes rendering frames; 0 = number of cores, at most 4
    scale: int | None = None
    systems_per_page: int | None = None
    layout: str = "pages"
    auto_layout: bool = False
    min_page_seconds: float = 5.0
    min_scale: int = 60
    style: str = "plain"
    background: str | None = None  # path to the artwork (cinematic)
    title: str | None = None
    subtitle: str | None = None
    author: str | None = None
    reveal: str = "wipe"
    intro: float = 0.0
    outro: float = 0.0
    credits: tuple[str, ...] = ()
    ahead: float | None = None
    glow: float = 1.0
    theme: str = "light"
    accent: str | None = None
    crf: int = 20
    offset: float = 0.0
    fit: bool = False
    auto_sync: bool = False
    tail: float = 1.0
    start: float | None = None  # --from, seconds of the recording
    end: float | None = None  # --to

    @classmethod
    def from_dict(cls, data: dict) -> RenderOptions:
        """From plain data (JSON): lists become tuples, unknown keys are an error."""
        names = {f.name for f in fields(cls)}
        unknown = sorted(set(data) - names)
        if unknown:
            raise ValueError(f"unknown render options: {', '.join(unknown)}")
        values = dict(data)
        if "size" in values:
            values["size"] = tuple(values["size"])
        if "credits" in values:
            values["credits"] = tuple(values["credits"] or ())
        opts = cls(**values)
        opts.validate()
        return opts

    def to_dict(self) -> dict:
        d = asdict(self)
        d["size"], d["credits"] = list(self.size), list(self.credits)
        return d

    @property
    def cinematic(self) -> bool:
        return self.style == "cinematic"

    def validate(self) -> None:
        """Raise ValueError for options that do not go together."""
        for name, value, allowed in (
            ("layout", self.layout, LAYOUTS),
            ("style", self.style, STYLES),
            ("reveal", self.reveal, REVEALS),
            ("theme", self.theme, tuple(sorted(THEMES))),
        ):
            if value not in allowed:
                raise ValueError(f"{name} must be one of {', '.join(allowed)}")
        w, h = self.size
        if w <= 0 or h <= 0 or w % 2 or h % 2:
            raise ValueError("size must be positive and even, like 1920x1080")
        if self.fps <= 0:
            raise ValueError("fps must be positive")
        if (self.intro or self.outro or self.credits) and not self.cinematic:
            raise ValueError("--intro, --outro and --credit need --style cinematic")
        if self.credits and not self.outro:
            raise ValueError("--credit lines go on the closing card: add --outro SECONDS")
        if self.layout == "stack" and not self.cinematic:
            raise ValueError(
                "--layout stack needs --style cinematic (the plain style stacks systems with "
                "--systems-per-page)"
            )
        if self.layout in ("scroll", "slide") and self.auto_layout:
            raise ValueError(
                "--auto-layout chooses page sizes; it does not apply to --layout scroll/slide"
            )


@dataclass
class RenderResult:
    output: Path
    frames: int
    duration: float  # seconds of video
    scale: int  # notation size used, in %
    anchors: list[Anchor] | None = None  # the anchors used (found ones with auto_sync)
    messages: list[str] = field(default_factory=list)  # what was also sent to `log`


@dataclass(frozen=True)
class _Clock:
    """Which moment of the recording and of the score each video frame shows.

    The video is: `intro` seconds of opening card, the excerpt `[start, start + length)` of the
    recording, then the closing card. Renderers see audio time counted from the start of the
    excerpt (negative during the opening card); the score stays at the excerpt's first moment
    during the opening card and at its last during the closing one."""

    warp: TimeWarp
    fps: int
    start: float
    length: float
    intro: float

    def at(self, n: int) -> tuple[float, float]:
        """(score time, audio time from the start of the excerpt) of frame `n`."""
        rel = n / self.fps - self.intro
        return self.warp.to_score(self.start + min(max(rel, 0.0), self.length)), rel

    def to_audio(self, score_time: float) -> float:
        return self.warp.to_audio(score_time) - self.start


def _make_renderer(score, opts: dict):
    if opts["cinematic"]:
        art = Image.open(opts["background"]) if opts["background"] else None
        return CinematicRenderer(
            score,
            size=opts["size"],
            background=art,
            title=opts["title"],
            subtitle=opts["subtitle"],
            author=opts["author"],
            glow=opts["glow"],
            reveal=opts["reveal"],
            intro=opts["intro"],
            outro=opts["outro"],
            credits=opts["credits"],
            scroll=opts["scroll"],
            ahead=opts["ahead"],
        )
    return FrameRenderer(
        score,
        size=opts["size"],
        theme=opts["theme"],
        accent=opts["accent"],
        center=opts["center"],
        scroll=opts["scroll"],
    )


# One renderer per worker process, built once by the pool initializer.
_WORKER: dict = {}


def _worker_init(score, opts, clock):
    cv2.setNumThreads(1)  # the processes are the parallelism
    renderer = _make_renderer(score, opts)
    renderer.to_audio = clock.to_audio
    _WORKER.update(renderer=renderer, clock=clock)


def _frame(renderer, clock: _Clock, n: int) -> bytes:
    score_time, audio_time = clock.at(n)
    return renderer.frame(score_time, audio_time=audio_time, total=clock.length).tobytes()


def _worker_frames(span: tuple[int, int]) -> list[bytes]:
    return [_frame(_WORKER["renderer"], _WORKER["clock"], n) for n in range(*span)]


@dataclass
class _Job:
    score: Score
    opts: dict
    warp: TimeWarp
    music_end: float
    scale: int
    anchors: list[Anchor] | None
    start: float  # the excerpt of the recording shown
    end: float


def _prepare(
    score_path: str | Path,
    audio: str | Path | None,
    o: RenderOptions,
    anchors: list[Anchor] | None,
    say: Log,
    step: Progress,
) -> _Job:
    o.validate()
    width, height = o.size
    cinematic = o.cinematic
    scale = o.scale
    systems_per_page = o.systems_per_page
    if scale is None:  # sizes chosen for 1080p; the smaller side sets the proportion, so a
        # vertical 1080x1920 video gets the same notation size as a horizontal 1920x1080 one
        scale = max(round((110 if cinematic else 80) * min(width, height) / 1080), 20)
        if height > width:  # vertical: a little smaller, so a system holds about three measures
            scale = round(scale * 0.86)
    scroll = None if o.layout == "pages" else o.layout
    strip = scroll in ("scroll", "slide")
    if cinematic:
        systems_per_page = 1
    step("layout", 0.0)
    if o.auto_layout:
        layout = choose_layout(
            score_path,
            width=width,
            height=height,
            min_page_seconds=o.min_page_seconds,
            min_scale=o.min_scale,
            systems=(1,) if cinematic else (1, 2, None),
        )
        scale, systems_per_page = layout.scale, layout.systems_per_page
        say(f"layout: {layout.describe()}")
        if not layout.reached_goal:
            say(
                f"warning: no layout keeps every page up for {o.min_page_seconds:g} s; "
                "using the best one found (lower --min-scale or --min-page-seconds)"
            )

    def engrave(scale: int) -> Score:
        return load_score(
            score_path,
            width=width,
            height=height,
            scale=scale,
            systems_per_page=systems_per_page,
            strip=strip,
        )

    score = engrave(scale)
    if cinematic and not strip and scroll != "stack" and o.scale is None:
        # a tall system (a reduction with two pianos and a harp) must fit between the title and
        # the author: shrink the notation until the tallest one does
        tallest = max(
            (b.y1 - b.y0 for svg in score.pages for b in parse_page(svg).systems), default=0
        )
        room = FIT_HEIGHT * height
        if tallest > room:
            scale = max(int(scale * room / tallest), 20)
            say(f"notation scaled to {scale}% so every system fits")
            score = engrave(scale)
    warning = timemap_warning(score)
    if warning:
        say(f"warning: {warning}")
    opts = {
        "size": tuple(o.size),
        "cinematic": cinematic,
        "background": o.background,
        "title": o.title or "",
        "subtitle": o.subtitle or "",
        "author": o.author or "",
        "glow": o.glow,
        "reveal": o.reveal,
        "intro": o.intro,
        "outro": o.outro,
        "credits": tuple(o.credits),
        "theme": o.theme,
        "accent": o.accent,
        "center": bool(systems_per_page),
        "scroll": scroll,
        "ahead": o.ahead if o.ahead is not None else (2.0 if scroll else 0.0),
    }

    if audio:
        require_ffmpeg()
        audio_duration = probe_duration(audio)
    else:
        audio_duration = None
    if anchors:
        validate_anchors(score, anchors)
    elif o.auto_sync:
        if not audio:
            raise ValueError("--auto-sync needs an audio file")
        step("sync", 0.0)
        result = suggest_anchors(score, audio, audio_duration=audio_duration)
        anchors = result.anchors
        say(
            f"auto-sync: {result.matched}/{result.total} attacks matched, "
            f"{len(anchors)} anchors, largest drift {result.max_drift:.2f} s"
        )
    else:
        anchors = None
    warp = build_warp(
        score, audio_duration=audio_duration, offset=o.offset, fit=o.fit, anchors=anchors
    )
    music_end = audio_duration or (warp.to_audio(score.duration) + o.tail)
    start = o.start or 0.0
    end = min(o.end, music_end) if o.end is not None else music_end
    if not 0 <= start < end:
        raise ValueError(f"--from must come before --to (and before the end, {music_end:.1f} s)")
    return _Job(score, opts, warp, music_end, scale, anchors, start, end)


def _sayer(log: Log | None, messages: list[str]) -> Log:
    def say(text: str) -> None:
        messages.append(text)
        (log or _quiet)(text)

    return say


def preview(
    score: str | Path,
    output: str | Path,
    at: float,
    *,
    audio: str | Path | None = None,
    options: RenderOptions | None = None,
    anchors: list[Anchor] | None = None,
    log: Log | None = None,
) -> Path:
    """One PNG frame of the video, at `at` seconds of the recording (`render --preview`)."""
    o = options or RenderOptions()
    job = _prepare(score, audio, o, anchors, _sayer(log, []), _no_progress)
    renderer = _make_renderer(job.score, job.opts)
    clock = _Clock(job.warp, o.fps, 0.0, job.music_end, 0.0)  # no excerpt or cards in a still
    renderer.to_audio = clock.to_audio
    out = Path(output)
    renderer.frame(job.warp.to_score(at), audio_time=at, total=job.music_end).save(out)
    return out


def render(
    score: str | Path,
    output: str | Path,
    *,
    audio: str | Path | None = None,
    options: RenderOptions | None = None,
    anchors: list[Anchor] | None = None,
    progress: Progress | None = None,
    cancel: Callable[[], bool] | None = None,
    log: Log | None = None,
) -> RenderResult:
    """Render the video (the `render` command). `progress("frames", f)` follows the frames;
    when `cancel()` turns true the render stops, the unfinished file is removed and `Cancelled`
    is raised."""
    o = options or RenderOptions()
    messages: list[str] = []
    say = _sayer(log, messages)
    step = progress or _no_progress
    stop = cancel or (lambda: False)
    job = _prepare(score, audio, o, anchors, say, step)

    start = o.start or 0.0
    end = min(o.end, job.music_end) if o.end is not None else job.music_end
    if not 0 <= start < end:
        raise ValueError(
            f"--from must come before --to (and before the end, {job.music_end:.1f} s)"
        )
    clock = _Clock(job.warp, o.fps, start, end - start, o.intro)
    require_ffmpeg()
    total_s = o.intro + clock.length + o.outro
    n_frames = math.ceil(total_s * o.fps)
    jobs = o.jobs if o.jobs else min(os.cpu_count() or 1, 4)
    reported = [-1]

    def advance(n: int) -> None:
        if stop():
            raise Cancelled("render cancelled")
        percent = 100 * n // max(n_frames, 1)
        if percent > reported[0]:
            reported[0] = percent
            step("frames", n / max(n_frames, 1))

    def frames_single():
        renderer = _make_renderer(job.score, job.opts)
        renderer.to_audio = clock.to_audio  # screen swaps are timed on the recording
        for n in range(n_frames):
            advance(n)
            yield _frame(renderer, clock, n)

    def frames_parallel():
        spans = [(a, min(a + CHUNK, n_frames)) for a in range(0, n_frames, CHUNK)]
        ctx = multiprocessing.get_context("spawn")  # same everywhere, Windows included
        # A few chunks at a time, and on the way out (cancel, error, done) the pool is closed, not
        # terminated: terminate() kills workers, and on Python 3.10 a worker killed while sending
        # its frames back leaves the result queue locked, so terminate() waits forever (seen in CI
        # and here, about 1 cancel in 10 to 30). Waiting for the few chunks in flight is cheap.
        todo = iter(spans)
        pending: deque = deque()
        pool = ctx.Pool(jobs, _worker_init, (job.score, job.opts, clock))

        def queue_next() -> None:
            span = next(todo, None)
            if span is not None:
                pending.append((span[0], pool.apply_async(_worker_frames, (span,))))

        try:
            for _ in range(AHEAD * jobs):
                queue_next()
            while pending:
                first, result = pending.popleft()
                chunk = result.get()
                queue_next()
                advance(first)
                yield from chunk
        finally:
            deadline = time.monotonic() + DRAIN_SECONDS
            for _, r in pending:
                r.wait(max(0.0, deadline - time.monotonic()))
            if all(r.ready() for _, r in pending):
                pool.close()
            else:  # a worker is stuck: terminate is the only way out
                pool.terminate()
            pool.join()

    out = Path(output)
    excerpt = o.start is not None or o.end is not None
    encode(
        (frames_single if jobs == 1 else frames_parallel)(),
        size=tuple(o.size),
        fps=o.fps,
        out=out,
        audio=audio,
        crf=o.crf,
        audio_delay=o.intro,
        duration=total_s if (o.intro or o.outro or excerpt) else None,
        audio_start=start,
        audio_length=clock.length if excerpt else None,
        fade_out=o.end is not None and end < job.music_end,
    )
    step("done", 1.0)
    return RenderResult(out, n_frames, total_s, job.scale, job.anchors, messages)


# --- reduce ----------------------------------------------------------------------------------


@dataclass
class ReduceResult:
    musicxml: Path  # for MuseScore
    mei: Path  # for render: hides empty staves
    pdf: Path | None
    pdf_pages: int
    warnings: list[str]
    reduction: object  # reduce.Reduction, for a closer look (melody per measure, modes)
    full_score: object  # orchestra.FullScore


def reduce(
    score: str | Path,
    output: str | Path | None = None,
    *,
    title: str | None = None,
    pdf: str | Path | None = None,
) -> ReduceResult:
    """Reduce a full score to a melody staff over piano (the `reduce` command, experimental)."""
    from .orchestra import load_full_score
    from .reduce import reduce_score
    from .reduce_xml import write_mei, write_musicxml, write_pdf

    fs = load_full_score(score)
    red = reduce_score(fs)
    out = Path(output or Path(score).with_suffix(".reduction.musicxml"))
    write_musicxml(red, out, title=title)
    mei = out.with_suffix(".mei")
    write_mei(out, mei)
    pages = write_pdf(mei, pdf) if pdf else 0
    return ReduceResult(out, mei, Path(pdf) if pdf else None, pages, list(red.warnings), red, fs)
