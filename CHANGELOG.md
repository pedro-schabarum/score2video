# Changelog

## Unreleased

- `api.score_map(score)`: what a page needs to place anchors on the engraved score and follow
  them live, as JSON-ready data: the score time of each attack per measure (what an anchor
  `{measure, note}` pins), of every note, rest and measure, and the attack each note starts at.
  `note_times` is this warped through the anchors; the web editor redoes it in the browser.
- A render with several processes (`--jobs` above 1, the default on a machine with more than one
  core) could hang forever when it stopped early (cancelled, or an error while writing frames):
  the pool was terminated while a worker was sending frames back, and on Python 3.10 that leaves
  the pool's result queue locked. The frames are now asked for a few chunks at a time, and on the
  way out the chunks in flight are waited for (30 s at most) and the pool is closed, not killed.
  It was the CI run on Python 3.10 that hung for more than 25 minutes on 23/12.
- Tests: `pytest-timeout` (300 s per test) in the dev extra, so a hang fails with the threads'
  stacks instead of holding CI.
- Packaging: `license` as an SPDX string (`"MIT"`, with `license-files`), setuptools 77 or newer.
  The old table form stops building on 2027-02-18.

## 0.7.0 (2026-12-23)

The core as a Python API, ready for the web app's workers.

- `score2video.api`: the commands as functions for other programs (the coming web app's
  workers). `info`, `sync`, `render`, `preview` and `reduce` take paths and plain options and
  return objects; nothing is printed. The command line now goes through it.
- Progress: `sync(..., progress=fn)` and `render(..., progress=fn)` call `fn(stage, fraction)`.
- Cancelling: `render(..., cancel=fn)` stops when `fn()` turns true, kills ffmpeg, removes the
  unfinished file and raises `api.Cancelled`. Any error while frames are written now also removes
  the half-written video.
- `RenderOptions`: one field per `render` flag, from and to JSON (`from_dict`, `to_dict`), with the
  checks the command line made (layout and style that clash, credits without a closing card).
- `report_data(score, result)`: the sync report as JSON-ready data (attacks, onsets, anchors,
  speed, measures, stretches to check). The HTML page is drawn from it, byte for byte as before.
- `note_times(score, anchors)`: the audio time of every note, rest and measure, by the ids drawn
  on the pages.
- Anchors without files: `anchors_from_json`, `anchors_to_json` and `validate_anchors`.
  `anchors_to_json` moved from `autosync` to `sync` (also in `api`).
- Element ids are now seeded from a checksum of the file (`xmlIdChecksum`): the same file gives
  the same ids in every process. Ids written in the file are kept as before.

## 0.6.1 (2026-12-23)

- `sync`: when a piece is aligned by chroma (orchestral legato, soft openings), each attack then
  moves to where the energy of its own notes rises fastest, within 0.3 s, and the corrections are
  smoothed over 4 attacks either side. Notes that kept lighting up late under sounds still ringing
  (the harp arpeggios opening Yule) now light up on their attack. Chroma forced on eval/: Bach10
  median 87.5 to 59.2 ms, MAESTRO median of medians 45.9 to 40.2 ms. Pieces aligned by their
  attacks don't change.

## 0.6.0 (2026-12-23)

The orchestral reduction (`score2video reduce`), built from the composer's review of Yule and
the Cantiga do Mago, and a faster, leaner, better measured sync.

- `reduce`: part names that MuseScore escapes twice ("Horn 1 &amp;amp; 3") are read plain.
- `sync`: long pieces align their chroma in two passes, a coarse one on 0.5 s blocks and the fine
  one within 8 s of it, so memory grows with the length instead of its square (20 minutes: 76 MB
  instead of 2.3 GB a matrix). Used above 60 million cells; forced on every piece it gives the
  same results on MAESTRO and Bach10.
- `sync`: the final chord must be heard (at least 5% of the music's level): a faint sound in the
  silence after the end no longer passes for it (Chopin op. 10 no. 10: +6.25 s to -7 ms).
- `eval/`: MAESTRO is scored with ASAP's note alignment (every attack, by the MusicXML's note
  ids) instead of beats spread over each measure, and each recording is cut where the piece
  ends. `S2V_TWO_PASS=1` and `S2V_SET=NAME=value` try other settings.
- Scrolling layouts (`scroll`, `slide`): a key signature that changes along the piece now changes
  the fixed clef and key at the left edge too, once the change has passed under it (it kept
  the opening key before). Clef changes still keep the opening clef there.
- `reduce`: dynamics, hairpins and expression words (cresc., dim., morendo...) are kept, under
  each written part's first staff and at their place in the measure. Each part takes them from
  the instrument with most notes in it there (the melody from the one playing it), so a marking
  the whole orchestra shares is written once; a dynamic already in force is not repeated and a
  hairpin always closes. Only tempo words stay above the top staff.
- `reduce`: a block is not split in two systems where that would leave one line alone, away from
  the rest of its section (a flute over the other woodwinds): the next jump is tried, or the
  block stays together.
- `reduce`: not every passage has a tune. Where a group plays in one rhythm (a chorale, a tutti)
  nobody is the melody: the lines split by register into two piano systems. In the climax, with
  several families in several rhythms, the reduction becomes an expanded piano of four staves by
  register; each family's lines split where they lie a fifth or more apart, octave doublings of a
  figure are left out (the bass stays) and a layer keeps its staff while it stays near it. Each
  mode starts a new system, and an empty melody staff takes the clef of the next tune, so it
  hides. `--pdf` keeps those breaks and hides empty staves (`condense: auto`).
- `reduce`: a harp or piano (any part on a grand staff) keeps a grand staff of its own, labelled,
  with its notes as written: never the melody, never mixed into the reduction, and a voice that
  runs from one hand into the other crosses staves instead of being cut in two. Held chords no
  longer make a block (a block is a group moving together); notes tied over the bar are not
  attacks.
- `reduce`: a block is written by its shape, over the whole passage: two systems when it holds
  two groups (an octave or more between its lines), one system of three staves (treble, bass,
  bass) when one group in doublings spans two octaves or more, else one piano. Grace notes are
  kept in every staff, not only on the melody.
- `render` keeps a reduction's system breaks (its `.mei` from `reduce`), so in the paged layouts
  each system only shows the staves it uses; other scores still break where the video needs.
- `reduce`: tuplets are written as tuplets (`time-modification` and brackets) instead of plain
  notes; MusicXML divisions go from 24 to 1680 per quarter, for quintuplets and septuplets.
- `score2video reduce` (experimental): reduces a full orchestral score to a melody staff, labelled
  with the instrument that has the tune, over a two-staff piano part, and can engrave it to a PDF
  for review (`--pdf`, every measure numbered).
  - The melody is guessed measure by measure from musical cues (the only line that moves, entries
    after rests, scale runs and pedals left out, a moving inner voice in a chorale, a moving line
    over a high held note) and smoothed so it stays with one instrument; unsure stretches are
    flagged.
  - The piano part keeps real lines: each line stays on one staff while its register allows,
    lines in the same rhythm become chords, at most two voices per staff, melody doublings and
    percussion left out, chords without seconds and with at most three notes.
  - `8va` on the upper staves where a whole measure sits high enough to read cleanly with it.
  - Also writes an MEI copy marked so that empty staves are hidden in a system (the melody staff
    where nobody has the tune, the piano under a solo); `render` hides them (Verovio
    `condense: encoded`; other scores are unaffected).
  - Eighths and shorter are beamed (two beats in 2/4 and 4/4, a dotted quarter in compound
    time, one beat otherwise).
- Cinematic style: each rest is revealed at its own start (from the timemap), like a note;
  before, it took the time of the nearest note and could show early and flicker under the wipe.
- `sync` / `--auto-sync` finds a note that sounds from the very start of the recording. Exported
  tracks start right on the first note (~0.05 s of MP3 encoder delay), so the first analysis
  window had no silence to rise from: the note went unseen and a weak edge peak ~0.2 s later
  took its place. On a real album the first note lit 0.2 s late in one piece, and in another the
  first attack was matched to the second note, squeezing the first four. The onset detection now
  pads the start with silence; onsets elsewhere do not move (Bach10 within 1 ms).
- `sync` / `--auto-sync` keeps a quiet opening that swells later. Onsets far weaker than the
  ones after them were dropped as noise before the music (pedal, breath, bench), and an
  orchestral piece opening with soft strings lost its first twelve seconds to a swell three
  times as strong: chroma's path was squeezed onto it, measures 2-11 in one second. When chroma
  (trusted) hears the music start more than 2 s before the first onset kept, the onsets come
  back. Noise right before the first note, as on MAESTRO, is still left out.
- `sync` / `--auto-sync` is several times faster: the matching (Viterbi) is vectorised with numpy
  per score attack instead of looping over every candidate in Python. On synthetic pieces of
  1500 attacks the tempo-only search went from ~12 s to ~1.1 s per starting tempo, and `sync`
  tries four of them; on `examples/presto.musicxml` the whole `suggest_anchors` went from 19.5 s
  to 2.4 s. The result is the same path and the same anchors: the old loop stays in
  `tests/viterbi_reference.py` and the tests compare both, ties included.

## 0.5.0 (2026-12-19)

- `info`, `sync` and `render` warn when the score's timemap goes backwards (a measure that starts
  before the one played before it). That comes from a score Verovio could not import cleanly,
  such as Chopin's Barcarolle from ASAP, and makes both the video and the sync meaningless.
- `sync` / `--auto-sync` waits for the final chord. After a final ritardando the last attack was
  left out (or the whole piece slipped by one attack to avoid it) and the warp carried the earlier
  tempo on, lighting the last chord seconds early; sometimes it landed on the pedal coming up
  instead. The final chord is now the last onset near the end where the sound gets louder. On 46
  MAESTRO piano recordings, scored with ASAP: last attack within 50 ms in 40 (was 12), more than
  1 s off in 6 (was 16). The rest of each piece is unchanged.
- `sync` / `--auto-sync` starts on the first note. Recordings open with the pedal, a breath or
  the bench, and often slower than the rest of the piece; the matching started on that noise or
  a few attacks into the score, putting the first notes up to a second off. Weak onsets before
  the music are now left out, and starting after the first attack costs far more. On MAESTRO:
  first attack within 50 ms in 13 of 13 openings that went wrong, and 18 of 22 (was 15) on a
  sample not used to tune it; the rest of each piece is unchanged.
- `sync` copes with several notes in a row that the detector cannot hear (a soft passage, the
  pedal): it may now skip up to ten attacks in a row instead of three. With more than three
  missing, the matching used to slip by one attack from there to the end. On 46 MAESTRO
  recordings: mean of the median errors 61 → 54 ms, beats within 100 ms 80.3% → 82.9% (Bach
  prelude BWV 860: 106 → 18 ms; Beethoven op. 31/1: 52 → 19 ms); Bach10 p90 419 → 395 ms. It takes
  about twice as long (14 → 30 s a piece on average, 60 s at worst). A few pieces get a worse p90
  (Glinka's Lark, Mozart variations, one Berceuse).
- `sync` writes a report page next to the anchors, `<score>.sync.html` (`--report PATH`,
  `--no-report`): how far each attack lands from a steady tempo, heard or not; the speed against
  the written tempo; and the stretches worth checking (runs of attacks not heard, tempo jumps and
  zig-zags), the heaviest twelve first, each with the `render --preview` time. On 46 MAESTRO
  recordings the stretches covered 14% of the time with a median error of 201 ms inside them and
  16 ms outside.
- `sync` reports when the first note comes ("first note at 1.03 s (m. 1)"). It used to print the
  median offset over the opening as "lead-in", which said 6.96 s for a piece starting at 1.03 s.

## 0.4.0 (2026-12-18)

- `sync` / `--auto-sync`: when too few attacks can be heard to follow the score (legato strings,
  soft orchestral recordings), falls back to aligning pitch content (chroma + DTW), smoothed and
  then pulled onto the onsets that are heard.
- `sync` / `--auto-sync` follows rubato. The chroma alignment now also checks the attack
  matching: where the tempo alone lost its place (the next attack earlier or later than a smooth
  tempo predicts), the matching is redone near the chroma path and may pick up again where it
  says. Steady pieces keep the tempo-only result, which is the more precise one there; a
  recording whose chroma does not resemble the score gets no say from it. On ASAP piano
  performances (rendered with FluidSynth) the median error on beats went from tens of seconds to
  15–35 ms in Chopin (op. 10 n.º 3, Berceuse), and stays at 11 ms on the Bach C major prelude.
  On Bach10 (ten chorales, real violin, clarinet, saxophone and bassoon) the median error on
  notes went from 368 to 63 ms.
- The chroma alignment is finer (50 ms frames instead of 100 ms) and also compares where notes
  start, by pitch class (onset chroma, after Ewert, Müller & Grosche 2009), with 15% of the
  weight. On the same performances: Chopin Berceuse (Tario) 83 → 21 ms, Rachmaninoff op. 32
  n.º 5 161 → 63 ms and 116 → 46 ms; the chroma path alone, in the Bach prelude, 203 → 43 ms.
- Onset detection runs in blocks: peak memory for a 4.5-minute recording went from ~1.1 GB to
  ~300 MB.
- Fix: anchors from the chroma path could tie once saved to milliseconds (or cross, when the
  score's timemap runs backwards), and the warp refused them ("anchors must be strictly
  increasing"). Such anchors are now dropped.

## 0.3.0 (2026-12-17)

- Scrolling layouts: `--layout scroll` (one long line under a fixed reading point, smoothed, slows
  and stops with the recording) and `--layout slide` (the line stands still and slides on near the
  right edge). The clef and key signature stay at the left edge. Both styles.
- `--ahead SECONDS` (cinematic): each note fades in, dimmed, that long before it sounds, then
  lights up on its attack. Default 2 when scrolling, 0 with pages.
- Vertical video: `--layout stack` (cinematic; systems one under the other, moving up as the music
  goes on), `--from`/`--to` excerpts with the music faded at the cut, default `--scale` that
  follows the smaller side (a little smaller in a vertical frame), titles that shrink to fit.
- Fixed: the glow of notes at the top or bottom of a system was cut straight at the edge of its
  band (visible with `--glow 2`). Verovio layout warnings are no longer printed.

## 0.2.0 (2026-12-17)

### Cinematic style (`--style cinematic`)
- Blurred, darkened artwork behind the score (`--background`), with vignette, slow zoom and film
  grain; dark artwork is lifted so it still reads. Without artwork a smoky backdrop is generated.
- Staves, clefs and key signatures at half opacity from the start; each note lights up at its
  attack with a warm glow that settles to ice white, and a soft golden light follows the music.
- `--reveal wipe` (soft left-to-right, the default) or `--reveal pop` (each note appears whole).
- `--glow`: a white-hot flash and a larger halo per note; halos are never cut by the next note.
- Title, subtitle and author in IM Fell English (bundled, SIL OFL).
- `--intro`: opening card; the title and author glide into place as the music starts.
- `--outro` and `--credit`: closing card with credit lines.
- Page swaps follow the recording; after a held note or fermata the swap is short and ends on the
  next attack, so the held chord stays lit while it sounds.

### Synchronisation
- `score2video sync` and `render --auto-sync`: anchors found from the audio itself (spectral-flux
  onsets, Viterbi matching with a smoothly changing tempo, fermatas and breaths allowed), then
  reduced to the few that matter. A beam search keeps it fast on long pieces.
- Note-level anchors (`{"measure": 40, "note": 3, "time": 64.5}`) for ritardandi.

### Layout and speed
- `--systems-per-page` and `--auto-layout` (pages never flip faster than `--min-page-seconds`).
- The default `--scale` follows the video height, so 720p looks like 1080p, only smaller.
- OpenCV compositing (about 35 ms per 1080p frame) and `--jobs` for several processes.

### Examples
- `examples/make_rubato.py`: a synthesised piece with accelerando, ritardando and two fermatas,
  used to test the synchronisation against known timings.

## 0.1.0 (2026-12-15)

- First release: `score2video info` and `score2video render` (MusicXML or MEI plus audio to an MP4
  with a cursor and the current measure highlighted), Verovio engraving, light and dark themes,
  measure anchors, resvg rasterising so it installs with pip alone on Windows.
