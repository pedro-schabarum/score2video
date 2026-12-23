"""Command line interface: `score2video info` and `score2video render`."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

from . import __version__, api
from .frames import THEMES
from .sync import load_anchors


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


def _size(text: str) -> tuple[int, int]:
    try:
        w, h = text.lower().split("x")
        return int(w), int(h)
    except ValueError:
        raise argparse.ArgumentTypeError("size must look like 1920x1080") from None


def _say(text: str) -> None:
    print(text, file=sys.stderr)


def _info(args: argparse.Namespace) -> int:
    meta = api.info(args.score)
    if meta.timemap_warning:
        _say(f"warning: {meta.timemap_warning}")
    print(f"pages:    {meta.pages}")
    print(f"measures: {meta.measures}")
    print(f"duration: {meta.duration:.2f} s (at the tempo written in the score)")
    return 0


def _sync(args: argparse.Namespace) -> int:
    score = api.load_score(args.score)
    warning = api.timemap_warning(score)
    if warning:
        _say(f"warning: {warning}")
    pins = None
    if args.pins:
        try:
            given = load_anchors(args.pins)
            pins = [a for a in given if a.pinned] or [replace(a, pinned=True) for a in given]
            api.validate_anchors(score, pins)
        except ValueError as e:
            _say(f"error: {args.pins}: {e}")
            return 2
    result = api.sync(score, args.audio, tolerance=args.tolerance, pins=pins)
    out = Path(args.output or Path(args.score).with_suffix(".anchors.json"))
    out.write_text(json.dumps(api.anchors_to_json(result.anchors), indent=2) + "\n")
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
        page = Path(args.report or Path(args.score).with_suffix(".sync.html"))
        html = api.render_report_html(api.report_data(score, result), title=Path(args.score).stem)
        page.write_text(html, encoding="utf-8")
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

    done = api.reduce(args.score, args.output, title=args.title, pdf=args.pdf)
    fs, red = done.full_score, done.reduction
    print(f"wrote {done.musicxml} (for MuseScore) and {done.mei} (for render: hides empty staves)")
    if done.pdf:
        print(f"wrote {done.pdf} ({done.pdf_pages} pages)")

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


def _options(args: argparse.Namespace) -> api.RenderOptions:
    return api.RenderOptions(
        size=args.size,
        fps=args.fps,
        jobs=args.jobs,
        scale=args.scale,
        systems_per_page=args.systems_per_page,
        layout=args.layout,
        auto_layout=args.auto_layout,
        min_page_seconds=args.min_page_seconds,
        min_scale=args.min_scale,
        style=args.style,
        background=args.background,
        title=args.title,
        subtitle=args.subtitle,
        author=args.author,
        reveal=args.reveal,
        intro=args.intro,
        outro=args.outro,
        credits=tuple(args.credit or ()),
        ahead=args.ahead,
        glow=args.glow,
        theme=args.theme,
        accent=args.accent,
        crf=args.crf,
        offset=args.offset,
        fit=args.fit,
        auto_sync=args.auto_sync,
        tail=args.tail,
        start=args.start,
        end=args.end,
    )


def _render(args: argparse.Namespace) -> int:
    options = _options(args)
    anchors = load_anchors(args.anchors) if args.anchors else None
    if args.preview is not None:
        out = api.preview(
            args.score,
            args.output or "preview.png",
            args.preview,
            audio=args.audio,
            options=options,
            anchors=anchors,
            log=_say,
        )
        print(f"wrote {out}")
        return 0

    tenth = [-1]

    def progress(stage: str, fraction: float) -> None:
        if stage == "frames" and int(fraction * 10) > tenth[0]:
            tenth[0] = int(fraction * 10)
            _say(f"  {10 * tenth[0]:3d}%")

    done = api.render(
        args.score,
        args.output or Path(args.score).with_suffix(".mp4"),
        audio=args.audio,
        options=options,
        anchors=anchors,
        progress=progress,
        log=_say,
    )
    print(f"wrote {done.output} ({done.frames} frames, {done.duration:.1f} s)")
    return 0


def build_parser() -> argparse.ArgumentParser:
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
    sync_cmd.add_argument(
        "--pins",
        metavar="ANCHORS",
        help='anchors to keep as they are, fitting the rest around them: those marked "pin": '
        "true in the file, or all of them when none is (fix the passages the report flags)",
    )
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
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except (ValueError, RuntimeError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
