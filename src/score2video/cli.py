"""Command line interface: `score2video info` and `score2video render`."""

from __future__ import annotations

import argparse
import json
import math
import multiprocessing
import os
import sys
from dataclasses import dataclass
from pathlib import Path

import cv2
from PIL import Image

from . import __version__
from .autolayout import choose_layout
from .autosync import anchors_to_json, suggest_anchors
from .cinematic import CinematicRenderer
from .encode import encode, probe_duration, require_ffmpeg
from .frames import THEMES, FrameRenderer
from .layout import parse_page
from .score import Score, load_score, timemap_warning
from .sync import TimeWarp, build_warp, load_anchors

CHUNK = 6  # frames a worker returns at once
FIT_HEIGHT = 0.66  # cinematic: tallest system, as a share of the frame (title above, author below)


def _clock_time(text: str) -> float:
    """'70', '70.5', '1:10' or '1:10.5' to seconds."""
    try:
        parts = [float(p) for p in text.split(":")]
    except ValueError:
        raise argparse.ArgumentTypeError("time must look like 70, 70.5 or 1:10") from None
    if len(parts) > 3 or any(p < 0 for p in parts):
        raise argparse.ArgumentTypeError("time must look like 70, 70.5 or 1:10")
    seconds = 0.0
    for p in parts:
        seconds = seconds * 60 + p
    return seconds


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


def _size(text: str) -> tuple[int, int]:
    try:
        w, h = text.lower().split("x")
        return int(w), int(h)
    except ValueError:
        raise argparse.ArgumentTypeError("size must look like 1920x1080") from None


def _warn_timemap(score: Score) -> None:
    warning = timemap_warning(score)
    if warning:
        print(f"warning: {warning}", file=sys.stderr)


def _info(args: argparse.Namespace) -> int:
    score = load_score(args.score)
    _warn_timemap(score)
    print(f"pages:    {len(score.pages)}")
    print(f"measures: {len(score.measure_ids)}")
    print(f"duration: {score.duration:.2f} s (at the tempo written in the score)")
    return 0


def _sync(args: argparse.Namespace) -> int:
    score = load_score(args.score)
    _warn_timemap(score)
    result = suggest_anchors(score, args.audio, tolerance=args.tolerance)
    out = Path(args.output or Path(args.score).with_suffix(".anchors.json"))
    out.write_text(json.dumps(anchors_to_json(result.anchors), indent=2) + "\n")
    print(
        f"matched {result.matched} of {result.total} score attacks to {result.onsets} audio onsets"
        + (
            " (few attacks heard: aligned by pitch content, then onsets)"
            if result.method == "chroma"
            else ""
        ),
        file=sys.stderr,
    )
    lo, hi = result.rate_spread
    first = result.anchors[0]
    print(
        f"first note at {first.time:.2f} s (m. {first.measure}); largest drift from the written tempo "
        f"{result.max_drift:.2f} s; local tempo {lo:.2f}x to {hi:.2f}x",
        file=sys.stderr,
    )
    if not args.no_report:
        from .report import render_report

        page = Path(args.report or Path(args.score).with_suffix(".sync.html"))
        page.write_text(render_report(score, result, title=Path(args.score).stem), encoding="utf-8")
        print(f"report: {page} (open it in a browser)", file=sys.stderr)
    missed = result.total - result.matched
    if result.method == "onsets" and missed > 0.25 * result.total:
        print(
            f"warning: {missed} attacks unmatched; check the result with --preview before trusting it",
            file=sys.stderr,
        )
    print(f"wrote {out} ({len(result.anchors)} anchors)")
    return 0


def _reduce(args: argparse.Namespace) -> int:
    from .melody import NONE
    from .orchestra import load_full_score
    from .reduce import reduce_score
    from .reduce_xml import write_mei, write_musicxml, write_pdf

    fs = load_full_score(args.score)
    red = reduce_score(fs)
    out = Path(args.output or Path(args.score).with_suffix(".reduction.musicxml"))
    write_musicxml(red, out, title=args.title)
    mei = out.with_suffix(".mei")
    write_mei(out, mei)
    print(f"wrote {out} (for MuseScore) and {mei} (for render: hides empty staves)")
    if args.pdf:
        pages = write_pdf(mei, args.pdf)
        print(f"wrote {args.pdf} ({pages} pages)")

    names = {p.id: p.name for p in fs.parts}
    print("\nmelody (measures: line; ? = unsure, worth checking)", file=sys.stderr)
    runs: list[list] = []
    for g, m in zip(red.melody, fs.measures):
        if runs and runs[-1][0] == g.line:
            runs[-1][2] = m.number
            runs[-1][3].append(g.margin)
        else:
            runs.append([g.line, m.number, m.number, [g.margin]])
    for line, a, b, margins in runs:
        margin = sorted(margins)[len(margins) // 2]  # median: one shaky bar does not flag a run
        who = "-" if line == NONE else names[line[0]] + ("" if line[1] == "1" else f" ({line[1]})")
        span = a if a == b else f"{a}-{b}"
        flag = " ?" if margin < args.unsure else ""
        print(f"  {span:>9}  {who}{flag}", file=sys.stderr)
    for w in red.warnings:
        print(f"warning: {w}", file=sys.stderr)
    return 0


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


def _render(args: argparse.Namespace) -> int:
    width, height = args.size
    cinematic = args.style == "cinematic"
    chosen_scale = args.scale is not None
    if args.scale is None:  # sizes chosen for 1080p; the smaller side sets the proportion, so a
        # vertical 1080x1920 video gets the same notation size as a horizontal 1920x1080 one
        args.scale = max(round((110 if cinematic else 80) * min(width, height) / 1080), 20)
        if height > width:  # vertical: a little smaller, so a system holds about three measures
            args.scale = round(args.scale * 0.86)
    if (args.intro or args.outro or args.credit) and not cinematic:
        raise ValueError("--intro, --outro and --credit need --style cinematic")
    if args.credit and not args.outro:
        raise ValueError("--credit lines go on the closing card: add --outro SECONDS")
    scroll = None if args.layout == "pages" else args.layout
    if scroll == "stack" and not cinematic:
        raise ValueError(
            "--layout stack needs --style cinematic (the plain style stacks systems with "
            "--systems-per-page)"
        )
    strip = scroll in ("scroll", "slide")
    if strip and args.auto_layout:
        raise ValueError(
            "--auto-layout chooses page sizes; it does not apply to --layout scroll/slide"
        )
    if cinematic:
        args.systems_per_page = 1
    if args.auto_layout:
        layout = choose_layout(
            args.score,
            width=width,
            height=height,
            min_page_seconds=args.min_page_seconds,
            min_scale=args.min_scale,
            systems=(1,) if cinematic else (1, 2, None),
        )
        args.scale, args.systems_per_page = layout.scale, layout.systems_per_page
        print(f"layout: {layout.describe()}", file=sys.stderr)
        if not layout.reached_goal:
            print(
                f"warning: no layout keeps every page up for {args.min_page_seconds:g} s; "
                "using the best one found (lower --min-scale or --min-page-seconds)",
                file=sys.stderr,
            )
    score = load_score(
        args.score,
        width=width,
        height=height,
        scale=args.scale,
        systems_per_page=args.systems_per_page,
        strip=strip,
    )
    if cinematic and not strip and scroll != "stack" and not chosen_scale:
        # a tall system (a reduction with two pianos and a harp) must fit between the title and
        # the author: shrink the notation until the tallest one does
        tallest = max(
            (b.y1 - b.y0 for svg in score.pages for b in parse_page(svg).systems), default=0
        )
        room = FIT_HEIGHT * height
        if tallest > room:
            args.scale = max(int(args.scale * room / tallest), 20)
            print(f"notation scaled to {args.scale}% so every system fits", file=sys.stderr)
            score = load_score(
                args.score,
                width=width,
                height=height,
                scale=args.scale,
                systems_per_page=args.systems_per_page,
                strip=strip,
            )
    _warn_timemap(score)
    opts = {
        "size": args.size,
        "cinematic": cinematic,
        "background": args.background,
        "title": args.title or "",
        "subtitle": args.subtitle or "",
        "author": args.author or "",
        "glow": args.glow,
        "reveal": args.reveal,
        "intro": args.intro,
        "outro": args.outro,
        "credits": tuple(args.credit or ()),
        "theme": args.theme,
        "accent": args.accent,
        "center": bool(args.systems_per_page),
        "scroll": scroll,
        "ahead": args.ahead if args.ahead is not None else (2.0 if scroll else 0.0),
    }
    jobs = args.jobs if args.jobs else min(os.cpu_count() or 1, 4)
    renderer = _make_renderer(score, opts) if (args.preview is not None or jobs == 1) else None

    if args.audio:
        require_ffmpeg()
        audio_duration = probe_duration(args.audio)
    else:
        audio_duration = None

    if args.anchors:
        anchors = load_anchors(args.anchors)
    elif args.auto_sync:
        if not args.audio:
            raise ValueError("--auto-sync needs an audio file")
        result = suggest_anchors(score, args.audio, audio_duration=audio_duration)
        anchors = result.anchors
        print(
            f"auto-sync: {result.matched}/{result.total} attacks matched, "
            f"{len(anchors)} anchors, largest drift {result.max_drift:.2f} s",
            file=sys.stderr,
        )
    else:
        anchors = None
    warp = build_warp(
        score, audio_duration=audio_duration, offset=args.offset, fit=args.fit, anchors=anchors
    )
    music_end = audio_duration or (warp.to_audio(score.duration) + args.tail)
    start = args.start or 0.0
    end = min(args.end, music_end) if args.end is not None else music_end
    if not 0 <= start < end:
        raise ValueError(f"--from must come before --to (and before the end, {music_end:.1f} s)")
    if args.preview is not None:  # the excerpt and cards are not used for a still
        start, end, args.intro = 0.0, music_end, 0.0
    clock = _Clock(warp, args.fps, start, end - start, args.intro)
    if renderer is not None:
        renderer.to_audio = clock.to_audio  # screen swaps are timed on the recording

    if args.preview is not None:
        out = Path(args.output or "preview.png")
        score_time = warp.to_score(args.preview)
        renderer.frame(score_time, audio_time=args.preview, total=music_end).save(out)
        print(f"wrote {out}")
        return 0

    require_ffmpeg()
    total_s = args.intro + clock.length + args.outro
    n_frames = math.ceil(total_s * args.fps)
    out = Path(args.output or Path(args.score).with_suffix(".mp4"))

    def progress(n: int) -> None:
        step = max(n_frames // 10, 1)
        if n % step < CHUNK:
            print(f"  {100 * n // n_frames:3d}%", file=sys.stderr)

    def frames_single():
        for n in range(n_frames):
            if n % max(n_frames // 10, 1) == 0:
                print(f"  {100 * n // n_frames:3d}%", file=sys.stderr)
            yield _frame(renderer, clock, n)

    def frames_parallel():
        spans = [(a, min(a + CHUNK, n_frames)) for a in range(0, n_frames, CHUNK)]
        ctx = multiprocessing.get_context("spawn")  # same everywhere, Windows included
        with ctx.Pool(jobs, _worker_init, (score, opts, clock)) as pool:
            for (first, _), chunk in zip(spans, pool.imap(_worker_frames, spans), strict=True):
                progress(first)
                yield from chunk

    frames = frames_single if renderer is not None else frames_parallel
    excerpt = args.start is not None or args.end is not None
    encode(
        frames(),
        size=args.size,
        fps=args.fps,
        out=out,
        audio=args.audio,
        crf=args.crf,
        audio_delay=args.intro,
        duration=total_s if (args.intro or args.outro or excerpt) else None,
        audio_start=start,
        audio_length=clock.length if excerpt else None,
        fade_out=args.end is not None and end < music_end,
    )
    print(f"wrote {out} ({n_frames} frames, {total_s:.1f} s)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="score2video", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    info = sub.add_parser("info", help="print measures and duration of a score")
    info.add_argument("score", help="MusicXML (.musicxml, .xml, .mxl) or MEI file")
    info.set_defaults(run=_info)

    sync_cmd = sub.add_parser("sync", help="suggest anchors by matching the score to the audio")
    sync_cmd.add_argument("score", help="MusicXML (.musicxml, .xml, .mxl) or MEI file")
    sync_cmd.add_argument("audio", help="audio file (mp3, wav, ...)")
    sync_cmd.add_argument("-o", "--output", help="anchors file (default: <score>.anchors.json)")
    sync_cmd.add_argument(
        "--tolerance",
        type=float,
        default=0.03,
        help="seconds of error accepted when dropping redundant anchors (0.03)",
    )
    sync_cmd.add_argument(
        "--report",
        help="sync report page (default: <score>.sync.html); open it in a browser",
    )
    sync_cmd.add_argument("--no-report", action="store_true", help="do not write the report")
    sync_cmd.set_defaults(run=_sync)

    red = sub.add_parser(
        "reduce", help="reduce a full score to a melody staff over a piano part (experimental)"
    )
    red.add_argument("score", help="full score in MusicXML (.musicxml, .xml)")
    red.add_argument("-o", "--output", help="output MusicXML (default: <score>.reduction.musicxml)")
    red.add_argument("--pdf", help="also engrave the reduction to this PDF, for review")
    red.add_argument("--title", help="title written in the reduction")
    red.add_argument(
        "--unsure",
        type=float,
        default=0.5,
        help="melody guesses with a margin under this are flagged with ? (0.5)",
    )
    red.set_defaults(run=_reduce)

    render = sub.add_parser("render", help="render an animated-score video")
    render.add_argument("score", help="MusicXML (.musicxml, .xml, .mxl) or MEI file")
    render.add_argument(
        "audio", nargs="?", help="audio file (mp3, wav, ...); omit for silent video"
    )
    render.add_argument("-o", "--output", help="output path (default: <score>.mp4)")
    render.add_argument("--size", type=_size, default=(1920, 1080), help="video size (1920x1080)")
    render.add_argument("--fps", type=int, default=30)
    render.add_argument(
        "--jobs",
        type=int,
        default=0,
        help="processes used to render frames (default: number of cores, at most 4)",
    )
    render.add_argument(
        "--scale",
        type=int,
        default=None,
        help="notation size in %% (default: plain 80, cinematic 110 at 1080p, in proportion to the smaller side otherwise)",
    )
    render.add_argument(
        "--systems-per-page", type=int, metavar="N", help="max staff systems on screen at once"
    )
    render.add_argument(
        "--layout",
        choices=("pages", "scroll", "slide", "stack"),
        default="pages",
        help="pages: screens that swap (default); scroll: one long line that runs under a fixed "
        "reading point; slide: the line stands still and slides on near the right edge; stack: "
        "systems one under the other, moving up as the music goes on (cinematic; for vertical "
        "video)",
    )
    auto = render.add_argument_group("automatic layout")
    auto.add_argument(
        "--auto-layout",
        action="store_true",
        help="choose --scale and --systems-per-page so that pages do not flip too fast",
    )
    auto.add_argument(
        "--min-page-seconds", type=float, default=5.0, help="shortest page to accept (5)"
    )
    auto.add_argument("--min-scale", type=int, default=60, help="smallest notation size (60)")
    style = render.add_argument_group("cinematic style")
    style.add_argument("--style", choices=("plain", "cinematic"), default="plain")
    style.add_argument("--background", help="artwork behind the score (cinematic; default: smoke)")
    style.add_argument("--title", help="title at the top (cinematic)")
    style.add_argument("--subtitle", help="italic line under the title (cinematic)")
    style.add_argument("--author", help="name at the bottom (cinematic)")
    style.add_argument(
        "--reveal",
        choices=("wipe", "pop"),
        default="wipe",
        help="how notes appear (cinematic): wipe = smooth left to right, pop = each note whole",
    )
    style.add_argument(
        "--intro",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help="opening card with the title before the music starts (cinematic; 0 = none)",
    )
    style.add_argument(
        "--outro",
        type=float,
        default=0.0,
        metavar="SECONDS",
        help="closing card after the music: title and author glide back, credits appear (cinematic)",
    )
    style.add_argument(
        "--credit",
        action="append",
        metavar="LINE",
        help="credit line on the closing card; repeat for several (cinematic, needs --outro)",
    )
    style.add_argument(
        "--ahead",
        type=float,
        default=None,
        metavar="SECONDS",
        help="show each note dimmed this long before it sounds (cinematic; default 2 with "
        "--layout scroll/slide, 0 with pages; 0 = notes appear only as they sound)",
    )
    style.add_argument(
        "--glow",
        type=float,
        default=1.0,
        help="note glow (cinematic): 1 default, 2 flashes each note as it appears, 0 none",
    )
    render.add_argument("--theme", choices=sorted(THEMES), default="light")
    render.add_argument("--accent", help="cursor colour, e.g. '#c0392b'")
    render.add_argument("--crf", type=int, default=20, help="x264 quality, lower is better (20)")
    sync = render.add_argument_group("synchronisation")
    sync.add_argument("--offset", type=float, default=0.0, help="seconds of lead-in in the audio")
    sync.add_argument("--fit", action="store_true", help="stretch the score to fit the audio")
    sync.add_argument("--anchors", help="JSON file: measures pinned to audio times (rit., rubato)")
    sync.add_argument(
        "--auto-sync",
        action="store_true",
        help="find the anchors from the audio itself (see also the `sync` command)",
    )
    render.add_argument("--tail", type=float, default=1.0, help="seconds after the end (silent)")
    render.add_argument(
        "--from",
        dest="start",
        type=_clock_time,
        metavar="TIME",
        help="start the video at this moment of the recording, e.g. 1:10 (for a short excerpt)",
    )
    render.add_argument(
        "--to",
        dest="end",
        type=_clock_time,
        metavar="TIME",
        help="end the video at this moment of the recording; the music fades out",
    )
    render.add_argument(
        "--preview", type=float, metavar="SECONDS", help="write one PNG frame at this audio time"
    )
    render.set_defaults(run=_render)

    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except (ValueError, RuntimeError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
