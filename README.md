# score2video

[![CI](https://github.com/pedro-schabarum/score2video/actions/workflows/ci.yml/badge.svg)](https://github.com/pedro-schabarum/score2video/actions/workflows/ci.yml)

Turn a **MusicXML score** and an **audio recording** into an **animated-score video**: the engraved
page with a cursor that follows the music and the current measure highlighted, or a cinematic
style where each note lights up as it sounds over your artwork.

No AI involved. The score is engraved by [Verovio](https://www.verovio.org), the playback timing comes
from the score itself, and the video is encoded with ffmpeg.

![demo](docs/demo.gif)

<sub>*Flammen* (piano), cinematic style with `--intro 3 --reveal pop --glow 2`, synced to the recording. Score and artwork by the author. Changes: [CHANGELOG](CHANGELOG.md).</sub>

## Quick start

```bash
pip install -e .            # needs ffmpeg on your PATH
score2video info examples/scale.musicxml
score2video render examples/scale.musicxml recording.mp3 -o scale.mp4
```

Check the look and the sync on a single frame before rendering everything:

```bash
score2video render score.musicxml recording.mp3 --preview 12.5 -o frame.png   # frame at 12.5 s
```

### Cinematic style

`--style cinematic` gives the "dark film" look: the artwork behind the score blurred, darkened and
vignetted with a slow zoom and light grain; staves at half opacity; every note appearing at its
attack with a warm glow that settles to ice white; a soft golden light travelling along the staves;
a 0.6 s crossfade between screens (one staff system per screen) and fades in and out. Text is set in
IM Fell English (bundled, SIL Open Font License).

```bash
score2video render score.musicxml recording.mp3 --style cinematic \
    --background art.png --title "Flammen" --subtitle "para piano" --author "Pedro Schabarum" \
    --anchors anchors.json
```

`--reveal pop` makes each note appear whole at its attack instead of the default smooth left-to-right wipe (better for rhythmic music). `--intro 4` adds an opening card: the title large over the artwork, then it glides to the top (and the author to the bottom) as the staves appear and the music starts four seconds in (the video is that much longer). `--outro 7` adds a closing card: the score fades, the title and author glide back to the middle and the credit lines (`--credit "Composition and piano" --credit 2026`, repeat for more) appear before the video fades to black. `--glow 2` (or more) makes each note flash white-hot as it appears and leave a bigger halo, for music that needs more attention (`--glow 0` turns the glow off). Without `--background` a dark smoky backdrop is generated. `--scale` defaults to 110 at 1080p here (80 for the
plain style), and in proportion at other sizes, so a 720p video looks the same, only smaller; `--auto-layout` works too and keeps one system per screen. Frames are rendered by several
processes (`--jobs N`, default: the number of cores, at most 4): about 35 ms per frame, so
roughly 1.5 minutes for a 72 s video on two cores.

### Fast pieces: automatic layout

Few measures per screen reads well in slow music but flips the page every couple of seconds in fast
music. `--auto-layout` tries layouts from the most legible (large notation, one system) to the
densest and keeps the first one whose short pages stay up for at least `--min-page-seconds`
(default 5):

```bash
score2video render presto.musicxml presto.mp3 --auto-layout
# layout: scale 100, 2 systems per page, 6 pages, shortest ~6.0 s
```

`examples/make_presto.py` generates a fast two-staff test piece (`presto.musicxml`) and a matching
synthesised `presto.wav`: with `--scale 120 --systems-per-page 1` the screen changes every 2.4 s,
with `--auto-layout` never faster than 6 s. Use `--min-scale` to set how small the notation may get.

To choose by hand instead, put one staff system per screen and enlarge the notation:
`--systems-per-page 1 --scale 120` (about 4 measures per screen on a two-staff piano score).

### Scrolling layouts

Instead of screens that swap, the whole piece can be engraved as one long line:

```bash
score2video render score.musicxml recording.mp3 --layout scroll   # runs under a fixed reading point
score2video render score.musicxml recording.mp3 --layout slide    # stands still, slides on near the edge
```

- `scroll`: the line runs continuously and the music is read about a third of the way across. The
  motion is smoothed, and it slows down and stops with the recording (ritardandi, fermatas).
- `slide`: the line stays still while the music crosses the screen; near the right edge it slides
  left in under a second and the passage goes on just after the clef.

In both, the clef and key signature stay at the left edge (following key changes) and the music
fades out just before them. In the cinematic style each note fades in, dimmed, a little before it sounds and lights up on
its attack: `--ahead SECONDS` sets how long before (default 2 when scrolling, 0 with pages; `0`
makes notes appear only as they sound, a large value shows the whole line).
`--auto-layout` and `--systems-per-page` do not apply.

Useful options: `--theme dark`, `--accent "#e0b050"`, `--size 1280x720`, `--fps 24`, `--scale 70`
(notation size), `--crf 18` (quality). Run `score2video render --help` for all of them.

### Vertical video (Reels, Shorts, TikTok)

```bash
score2video render score.musicxml recording.mp3 --style cinematic --layout stack \
    --size 1080x1920 --intro 2 --from 0:20 --to 0:50
```

- `--layout stack` (cinematic): systems one under the other, the one being played just under the
  title and the next ones below; the stack moves up as the music goes on to the next system (timed
  like a page swap, so it waits for held notes) and the system left behind fades out.
- `--from` / `--to` keep only an excerpt of the recording (`70`, `1:10` or `1:10.5`); the music
  fades in and out at the cut, and `--intro` / `--outro` still add the cards.
- In a vertical frame the default `--scale` follows the width and is a little smaller, so a
  system holds about three measures; titles that would not fit shrink.
### Orchestral scores: `reduce`

A full score is too tall for a screen. `reduce` writes a reduction to film instead:

```bash
score2video reduce full-score.musicxml --pdf review.pdf     # -> full-score.reduction.musicxml + .mei
score2video sync full-score.reduction.mei recording.mp3
score2video render full-score.reduction.mei recording.mp3 --anchors full-score.reduction.anchors.json --style cinematic
```

- **Melody over a piano part.** The melody is guessed measure by measure and written on a staff of
  its own, labelled with the instrument playing it; everything else goes to two piano staves by
  real lines (a line stays on one staff while its register allows; doublings of the tune are
  left out; at most two voices a staff).
- **Blocks.** Where a group plays together (a chorale, a tutti in one rhythm) nobody is the
  melody: two piano systems when the passage holds two groups an octave or more apart, one system
  of three staves for one group in doublings over two octaves or more, else one piano.
- **Layers.** A climax with several families in several rhythms becomes an expanded piano of four
  staves by register; each family's lines split where they lie a fifth or more apart.
- A **harp or piano** keeps a grand staff of its own, its notes as written (voices crossing between
  the hands included). Tuplets, grace notes, dynamics and hairpins are kept.
- Each kind of passage starts a new system, and empty staves hide in the PDF and in the video
  (paged layouts). A tall system makes the cinematic style shrink the notation so it fits.

The `.mei` is what `render` should get: it marks the staves that may hide. The `.musicxml` opens
in MuseScore for corrections; `--pdf` engraves it with every measure numbered, for review.

## Synchronising with a real recording

### Automatic synchronisation

Instead of measuring anchors by hand, let the tool find them. It detects the note attacks in the
recording (spectral flux, no machine learning) and matches them to the attacks of the score,
allowing the tempo to drift smoothly, so a ritardando or a fermata is followed:

```bash
score2video sync score.musicxml recording.mp3 -o anchors.json      # write and inspect the anchors
score2video render score.musicxml recording.mp3 --auto-sync        # or find them while rendering
```

`sync` prints how many attacks were matched, when the first note comes, and the largest drift
from the written tempo; it warns when too many attacks are left unmatched. It also writes a report
page, `score.sync.html` (`--report PATH`, `--no-report`): a chart of how far each attack lands from
a steady tempo, heard or not, the speed against the written tempo, and a list of the stretches
worth checking, each with the `render --preview` time to look at it. On 46 MAESTRO piano
recordings those stretches covered 14% of the time and held the errors (median 201 ms inside them,
16 ms outside). Only anchors that the others cannot
reproduce within `--tolerance` (30 ms) are kept. It copes with a gradual ritardando, a held final
chord and a fermata in the middle of the piece, where the next attack comes seconds late. On
*Flammen* (MuseScore audio, with a *morendo*) it ends up within about 55 ms of anchors measured by
hand, a nearly constant 25 ms later, which is where the piano sample really starts to sound.
`examples/make_rubato.py` generates a test piece and a recording played with accelerando,
ritardando and a 3 s fermata, and the tests check that every attack is found within 60 ms. On
real recordings see [Status and limitations](#status-and-limitations); open the report, or check a
few frames with `--preview`, before rendering the whole piece.


By default the cursor follows the tempo written in the score. A human performance drifts, so there
are three levels of control:

| Situation | Option |
|---|---|
| The audio starts with silence | `--offset 1.2` |
| The whole recording is slower or faster than the score | `--fit` (stretches the score to the audio length) |
| Rubato, ritardandi, fermatas, tempo changes | `--anchors anchors.json` |

An anchors file pins measures to audio times; the cursor is interpolated linearly in between.
Measures are numbered from 1, in playback order:

```json
[
  {"measure": 1, "time": 0.40},
  {"measure": 9, "time": 17.25},
  {"measure": 17, "time": 36.80},
  {"end": 41.50}
]
```

For a ritardando, pin it note by note with `"note"`, which counts the attacks inside the measure
(1 is the downbeat). The intervals between attacks grow gradually, so one anchor per note keeps the
cursor on every note instead of spreading them evenly:

```json
[
  {"measure": 1,  "time": 0.02},
  {"measure": 40, "note": 1, "time": 63.855},
  {"measure": 40, "note": 2, "time": 64.174},
  {"measure": 40, "note": 3, "time": 64.499},
  {"measure": 41, "note": 1, "time": 66.183}
]
```

A good workflow: render with `--fit`, open a few `--preview` frames where the cursor is visibly off,
and add an anchor there.

## Python API

The command line is a thin layer over `score2video.api`, which a program (a web worker, a
notebook) can call directly: paths and plain options in, objects out, nothing printed.

```python
from score2video import api

result = api.sync("piece.musicxml", "piece.mp3", progress=print)  # progress(stage, fraction)
score = api.load_score("piece.musicxml")
data = api.report_data(score, result)  # the sync report as JSON-ready data
times = api.note_times(score, result.anchors)  # element id -> audio second, for a player page

options = api.RenderOptions.from_dict({"style": "cinematic", "title": "Piece"})  # = render flags
api.render(
    "piece.musicxml",
    "piece.mp4",
    audio="piece.mp3",
    anchors=result.anchors,
    options=options,
    progress=print,
    cancel=lambda: False,
)
```

- `RenderOptions` has one field per `render` flag (a test keeps them in step); `from_dict` and
  `to_dict` turn it into JSON and back, rejecting unknown keys and options that clash.
- `render(..., cancel=fn)` checks `fn()` between frames; when it turns true the render stops,
  ffmpeg is killed, the unfinished file is removed and `api.Cancelled` is raised.
- `anchors_from_json`, `anchors_to_json` and `validate_anchors` handle anchors without files.
- Element ids come from a checksum of the file, so the same file gives the same note ids in
  every process: a page drawn by one and note times computed by another match.
- `api.info`, `api.preview` and `api.reduce` mirror the other commands.

## How it works

```
 MusicXML ──► Verovio ──► SVG pages ─────────────► layout.py ──► positions of notes/measures (px)
                 │                                                        │
                 └──► timemap (note id → ms) ──► sync.py (audio → score time) ──► frames.py ──► ffmpeg ──► MP4
```

1. `score.py`: Verovio engraves pages sized exactly like the video and returns a *timemap* (which
   notes start at which millisecond).
2. `layout.py`: reads the SVG to find where each note, measure and system is on the page, in pixels.
3. `sync.py`: a piecewise-linear map from audio time to score time (offset, fit or anchors).
4. `frames.py`: for each frame, finds the cursor position (interpolating between notes), draws it
   over the pre-rendered page, and turns the page when the music moves to the next one.
5. `encode.py`: pipes raw frames into ffmpeg together with the audio.

## Status and limitations

Version 0.5 (0.6 in the making: `reduce`). Known limits:

- Verovio plays the score at its written tempo: it ignores text such as *morendo* or *rit.* and
  lengthens no fermata. A DAW or MuseScore export that slows down there needs anchors.
- Repeats follow Verovio's playback order; if your recording does not play them, use anchors.
- Pages are fixed-size: very dense scores need a smaller `--scale`. In a reduction one scale is
  chosen for the whole video, set by its tallest system.
- Scrolling layouts keep the opening clef at the left edge (key changes are followed); a
  reduction's staves do not hide there, since the whole piece is one system.
- Automatic sync is measured on real recordings with the scripts in [eval/](eval/README.md):
  32 piano performances from MAESTRO, scored with ASAP's note alignment (median of medians
  17 ms, 71% of attacks within 100 ms, the final chord within 50 ms in 23), and the Bach10 chorales (violin, clarinet, saxophone, bassoon:
  median 63 ms). Dense, rubato-heavy pieces stay near 100 ms, and more than ten notes in a row
  that the detector cannot hear can make the matching slip; the report points there, and anchors
  by hand fix it. Long pieces switch the chroma alignment to two passes, so memory grows with the
  length instead of its square.
- See [docs/ROADMAP.md](docs/ROADMAP.md) for what comes next and the job-queue service.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest
ruff check .
```

With Docker: `docker build -t score2video . && docker run --rm -v "$PWD:/work" score2video render score.musicxml audio.mp3 -o out.mp4`

## License

MIT. Verovio is LGPL-3.0 and is used as a library through its Python bindings. SVG rasterisation uses `resvg-py` (a wrapper around resvg), which installs with `pip` alone on Windows, macOS and Linux.
