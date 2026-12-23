"""Reduce a full orchestral score to a melody staff over a two-staff piano part.

The rules come from reviewing reductions with the composer:

* Staff 1 holds only the melody (see melody.py), labelled with the instrument playing it.
* The piano staves hold everything else, by real lines: each instrument line keeps its own rhythm,
  lines that move in the same rhythm become one voice in chords, and a line stays on one staff
  for as long as its register allows (no line is cut note by note between the two staves).
* At most two voices per staff. Accompaniment notes that double the melody (unison or octave, same
  rhythm) are dropped, the lower voice loses notes that double the upper one or sit less than a
  third below it, and chords lose seconds and keep at most three notes.
* Percussion is left out; grace notes are kept on the melody.
* An instrument written on a grand staff (harp, piano) keeps a grand staff of its own, with its
  notes on the staff where the score has them; it is never the melody nor mixed into the piano.

Not every passage has a tune over an accompaniment (`modes`):

* Blocks: a group plays together (a chorale, a tutti in one rhythm). Nobody is the melody; the
  lines split by register into two piano systems, the upper group over the lower one.
* Layers: the climax, with several families in several rhythms at once. An expanded piano of
  four staves (treble, treble, bass, bass) by register, without labels; each family's lines split
  where they lie far apart, and octave doublings of a figure are left out (the bass stays).
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from fractions import Fraction
from itertools import pairwise

from .melody import NONE, Guess, Line, guess_melody
from .orchestra import FullScore, Note

TREBLE_AT = 64  # a line moves up to the treble staff when its middle pitch reaches E4
BASS_AT = 55  # and down to the bass staff at G3 or lower; in between it stays where it was
MELODY_BASS_CLEF = 60  # melody passages centred below middle C are written in bass clef
DOUBLING = 0.9  # share of a line's notes doubling the melody that makes it a doubling
CLOSE = 3  # the lower voice keeps only notes at least a minor third under the upper one

MELODY, BLOCKS, LAYERS = "melody", "blocks", "layers"
BLOCK_LINES = 3  # a measure is a block when at least this many lines play...
BLOCK_SHARE = 2  # ...and the melody line shares its rhythm with this many others (or none leads)
LAYER_LINES = 12  # layers: at least this many lines...
LAYER_KINDS = 4  # ...in at least this many (family, rhythm) groups
SPLIT_GAP = 7  # a block splits in two systems at a jump of a fifth or more between lines...
GROUPS_GAP = 12  # ...when the passage has two groups: an octave or more between its lines
TUTTI_SPAN = 24  # one group spanning two octaves or more: one system of three staves
TUTTI_STAVES = (64, 52)  # lowest middle pitch of the tutti's staves 1-2 (E4, E3)
TUTTI_CLEFS = ("G", "F", "F")
LAYER_GAP = 7  # inside a family, lines this far apart become separate voices
LAYER_STAVES = (74, 60, 48)  # lowest middle pitch of staves 1-3 in layers (D5, C4, C3)
LAYER_STAY = 5  # a layer keeps last measure's staff while it is within a fourth of its range
CLEFS = {MELODY: ("G", "F", "G", "F"), BLOCKS: ("G", "F", "G", "F"), LAYERS: ("G", "G", "F", "F")}
FAMILIES = (
    ("woodwinds", ("flute", "piccolo", "oboe", "english", "clarinet", "bassoon", "fagot")),
    ("brass", ("horn", "trumpet", "trombone", "tuba", "cornet", "euphonium")),
    ("harp", ("harp", "piano", "celest", "keyboard")),
    ("strings", ("violin", "viola", "cello", "contrabass", "double bass")),
)


def family(name: str) -> str:
    low = name.lower()
    for fam, words in FAMILIES:
        if any(w in low for w in words):
            return fam
    return low


ABBREVIATIONS = {
    "piccolo": "Picc.",
    "flute": "Fl.",
    "oboe": "Ob.",
    "english horn": "E. H.",
    "clarinet": "Cl.",
    "bassoon": "Bsn.",
    "horn": "Hn.",
    "trumpet": "Tpt.",
    "trombone": "Tbn.",
    "tuba": "Tba.",
    "harp": "Hp.",
    "violins 1": "Vln. I",
    "violin 1": "Vln. I",
    "violins 2": "Vln. II",
    "violin 2": "Vln. II",
    "violin": "Vln.",
    "viola": "Vla.",
    "violoncello": "Vc.",
    "cello": "Vc.",
    "contrabass": "Cb.",
    "double bass": "Cb.",
    "piano": "Pno.",
}


def abbreviation(name: str) -> str:
    low = name.lower()
    for key, short in ABBREVIATIONS.items():  # dict order puts "violins 1" before "violin"
        if key in low:
            return short
    return name[:4] + "."


@dataclass
class Event:
    """One chord (or rest, when `notes` is empty) of one voice, inside one measure."""

    onset: Fraction  # from the start of the measure
    dur: Fraction
    notes: list[Note]
    tie_in: set[int] = field(default_factory=set)  # MIDI pitches tied from the previous event
    tie_out: set[int] = field(default_factory=set)
    graces: list[Note] = field(default_factory=list)

    @property
    def end(self) -> Fraction:
        return self.onset + self.dur


@dataclass
class ReducedMeasure:
    melody: list[Event]
    label: str | None  # instrument name shown when the melody changes hands
    melody_clef: str  # "G" or "F"
    # piano A (treble, bass) and piano B (treble, bass), each staff with up to two voices; piano B
    # is empty with a melody. In layers the four staves are one expanded piano (`clefs`).
    staves: list[list[list[Event]]]
    mode: str = MELODY
    clefs: tuple[str, ...] = CLEFS[MELODY]
    layout: str | None = None  # blocks: "two" systems, "three" staves in one, or "one" piano
    # dynamics, hairpins and expression words of each written part (0 melody, 1 piano A,
    # 2 piano B, 3 tutti, 4+ harp/piano): (onset in the measure, kind, value)
    marks: dict[int, list[tuple[Fraction, str, str]]] = field(default_factory=dict)


@dataclass
class Reduction:
    score: FullScore
    measures: list[ReducedMeasure]
    melody: list[Guess]
    warnings: list[str]
    grand: list[str] = field(default_factory=list)  # names of the parts with a grand staff


@dataclass
class _Seg:
    """The part of one note that falls inside one measure."""

    line: Line
    start: Fraction  # from the start of the measure
    dur: Fraction
    note: Note
    tie_in: bool
    tie_out: bool


def _segments(fs: FullScore) -> list[list[_Seg]]:
    out: list[list[_Seg]] = [[] for _ in fs.measures]
    for n in fs.notes:
        if n.grace:
            continue
        i = n.measure
        while i < len(fs.measures):
            m = fs.measures[i]
            a, b = max(n.onset, m.start), min(n.end, m.start + m.length)
            if a >= b:
                break
            out[i].append(_Seg((n.part, n.voice), a - m.start, b - a, n, n.onset < a, n.end > b))
            i += 1
    return out


def _events(segs: list[_Seg]) -> list[Event]:
    """Merge segments of lines that share one rhythm into chord events."""
    by_start: dict[tuple[Fraction, Fraction], Event] = {}
    for s in segs:
        ev = by_start.setdefault((s.start, s.dur), Event(s.start, s.dur, []))
        ev.notes.append(s.note)
        if s.tie_in:
            ev.tie_in.add(s.note.pitch)
        if s.tie_out:
            ev.tie_out.add(s.note.pitch)
    return sorted(by_start.values(), key=lambda e: e.onset)


def _rhythm(segs: list[_Seg]) -> tuple:
    return tuple(sorted((s.start, s.dur) for s in segs))


def _mean_pitch(segs: list[_Seg]) -> float:
    return sum(s.note.pitch * s.dur for s in segs) / sum(s.dur for s in segs)


def _clean_chord(ev: Event, keep_top: bool) -> None:
    """Unisons out, no seconds (the outer note of the pair stays), at most three notes."""
    notes = sorted({n.pitch: n for n in ev.notes}.values(), key=lambda n: -n.pitch)
    changed = True
    while changed and len(notes) > 1:
        changed = False
        for k in range(len(notes) - 1):
            if notes[k].pitch - notes[k + 1].pitch <= 2:
                del notes[k + 1 if keep_top else k]
                changed = True
                break
    if len(notes) > 3:
        top, bottom, middle = notes[0], notes[-1], notes[1:-1]
        outer = {top.pitch % 12, bottom.pitch % 12}
        fresh = [n for n in middle if n.pitch % 12 not in outer]
        notes = [top, (fresh or middle)[0], bottom]
    ev.notes = notes


def _uncross(upper: list[Event], lower: list[Event]) -> None:
    """Keep the lower voice out of the upper one's way without breaking a moving line.

    A held or chordal lower voice loses notes that double the upper voice or sit less than a
    third under it. A lower voice that moves (three or more attacks) is a real line: it only
    loses exact unisons struck together with the upper voice, and is otherwise allowed to cross.
    """
    moving = len(lower) >= 3
    for ev in lower:
        over = [u for u in upper if u.onset < ev.end and ev.onset < u.end]
        if moving:
            same = {
                n.pitch for u in over if u.onset == ev.onset and u.dur == ev.dur for n in u.notes
            }
            ev.notes = [n for n in ev.notes if n.pitch not in same]
            continue
        tops = [n.pitch for u in over for n in u.notes]
        if tops:
            floor = min(tops) - CLOSE
            ev.notes = [n for n in ev.notes if n.pitch <= floor]


def _assign_staves(
    by_line: dict[Line, list[list[_Seg]]], n_measures: int
) -> dict[Line, list[int | None]]:
    """Staff (0 treble, 1 bass) of each accompaniment line in each measure, with hysteresis."""
    out: dict[Line, list[int | None]] = {}
    for line, per_measure in by_line.items():
        staff: int | None = None
        row: list[int | None] = []
        for segs in per_measure:
            if not segs:  # resting or carrying the melody: decide afresh when it comes back
                row.append(None)
                staff = None
                continue
            mid = statistics.median(s.note.pitch for s in segs)
            if staff is None:
                staff = 0 if mid >= 60 else 1
            elif mid >= TREBLE_AT:
                staff = 0
            elif mid <= BASS_AT:
                staff = 1
            row.append(staff)
        out[line] = row
    return out


def _fit_two_voices(
    staves: list[list[list[_Seg]]], number: str, names: dict[Line, str], warnings: list[str]
) -> None:
    """Make each staff hold at most two rhythms: move a group to the other staff, or drop it."""

    def groups(st: list[list[_Seg]]) -> dict[tuple, list[list[_Seg]]]:
        g: dict[tuple, list[list[_Seg]]] = defaultdict(list)
        for segs in st:
            g[_rhythm(segs)].append(segs)
        return g

    for k in (0, 1):
        while len(gk := groups(staves[k])) > 2:
            ordered = sorted(gk.values(), key=lambda g: -_mean_pitch([s for x in g for s in x]))
            edge = ordered[-1] if k == 0 else ordered[0]  # the group nearest the other staff
            other = groups(staves[1 - k])
            if len(other) < 2 or _rhythm(edge[0]) in other:
                for segs in edge:
                    staves[k].remove(segs)
                    staves[1 - k].append(segs)
                continue
            inner = ordered[1:-1]
            victim = min(inner, key=lambda g: (len(g[0]), len(g)))
            for segs in victim:
                staves[k].remove(segs)
            who = ", ".join(sorted({names[segs[0].line] for segs in victim}))
            warnings.append(f"c.{number}: {who} left out (staff already has two rhythms)")


def _by_line(segs: list[_Seg]) -> dict[Line, list[_Seg]]:
    out: dict[Line, list[_Seg]] = defaultdict(list)
    for x in segs:
        out[x.line].append(x)
    return out


def modes(
    fs: FullScore, melody: list[Guess], segments: list[list[_Seg]] | None = None
) -> list[str]:
    """Melody, blocks or layers for each measure (see the module's notes).

    A run of one measure takes the mode before it, so a system does not switch back and forth."""
    segments = segments if segments is not None else _segments(fs)
    fam = {p.id: family(p.name) for p in fs.parts}
    raw: list[str | None] = []
    for i, segs in enumerate(segments):
        lines = _by_line(segs)
        # attacks inside the measure (a note tied over the bar is not one)
        rhythm = {
            line: tuple(sorted({x.start for x in own if not x.tie_in}))
            for line, own in lines.items()
        }
        kinds = {(fam[line[0]], r) for line, r in rhythm.items()}
        attacks = {t for r in rhythm.values() for t in r}
        lead = melody[i].line
        if len(lines) >= LAYER_LINES and len(kinds) >= LAYER_KINDS:
            raw.append(LAYERS)
        elif not segs or (len(attacks) <= 1 and lead not in rhythm):
            raw.append(None)  # silence, or chords held: they go on as the measure before
        elif len(lines) >= BLOCK_LINES and (
            lead not in rhythm
            or sum(r == rhythm[lead] for line, r in rhythm.items() if line != lead) >= BLOCK_SHARE
        ):
            raw.append(BLOCKS)
        else:
            raw.append(MELODY)
    held: list[str] = []
    for mode in raw:
        held.append(mode or (held[-1] if held else MELODY))
    # a run of one measure takes the mode before it
    out: list[str] = []
    for i, mode in enumerate(held):
        alone = (i + 1 >= len(held) or held[i + 1] != mode) and (not out or out[-1] != mode)
        out.append(out[-1] if out and alone else mode)
    return out


def _split_blocks(
    lines: dict[Line, list[_Seg]], fam: dict[str, str] | None = None
) -> tuple[list[list[_Seg]], list[list[_Seg]]]:
    """Upper and lower group of a block, at the widest jump between the lines' registers.

    A split that leaves one line alone, away from the rest of its section on the other side
    (the flute over oboes, clarinets and bassoon), is not taken: the next jump is tried, and
    with none left the block stays together."""
    ordered = sorted(lines.values(), key=lambda own: -_mean_pitch(own))
    if len(ordered) < 2:
        return ordered, []
    means = [_mean_pitch(own) for own in ordered]
    cuts = sorted(((means[j] - means[j + 1], j + 1) for j in range(len(means) - 1)), reverse=True)

    def stranded(alone: list[_Seg], others: list[list[_Seg]]) -> bool:
        if fam is None:
            return False
        return any(fam[o[0].line[0]] == fam[alone[0].line[0]] for o in others)

    for gap, k in cuts:
        if gap < SPLIT_GAP:
            break
        upper, lower = ordered[:k], ordered[k:]
        if len(upper) == 1 and stranded(upper[0], lower):
            continue
        if len(lower) == 1 and stranded(lower[0], upper):
            continue
        return upper, lower
    return ordered, []


def _widest_gap(segs: list[_Seg]) -> float:
    """The widest jump between neighbouring lines of a measure, by mean pitch. A jump from a
    line to one that doubles it in octaves (the basses under the cellos) does not count: the
    doubling widens the sound, it does not make a second group."""
    ordered = sorted(_by_line(segs).values(), key=lambda own: -_mean_pitch(own))
    return max(
        (
            _mean_pitch(high) - _mean_pitch(low)
            for high, low in pairwise(ordered)
            if not _doubles(low, high)
        ),
        default=0,
    )


def _block_layouts(segments: list[list[_Seg]], mode_of: list[str]) -> list[str | None]:
    """How each run of blocks is written: "two" systems when it holds two groups (an octave or
    more between its lines), else "three" staves in one system when one group spans two octaves
    or more (a tutti in doublings), else "one" piano. Decided over the whole run, so a system
    does not change shape from one measure to the next."""
    out: list[str | None] = [None] * len(mode_of)
    i = 0
    while i < len(mode_of):
        j = i
        while j < len(mode_of) and mode_of[j] == mode_of[i]:
            j += 1
        if mode_of[i] == BLOCKS:
            gaps, spans = [], []
            for segs in segments[i:j]:
                means = sorted((_mean_pitch(o) for o in _by_line(segs).values()), reverse=True)
                if len(means) >= 2:
                    gaps.append(_widest_gap(segs))
                    spans.append(means[0] - means[-1])
            gap = statistics.median(gaps) if gaps else 0
            span = statistics.median(spans) if spans else 0
            layout = "two" if gap >= GROUPS_GAP else "three" if span >= TUTTI_SPAN else "one"
            out[i:j] = [layout] * (j - i)
        i = j
    return out


def _add_graces(staves: list[list[list[Event]]], graces: dict, start: Fraction) -> None:
    """Grace notes before every event whose notes have them (one of each pitch)."""
    for voices in staves:
        for ev in (e for v in voices for e in v):
            found = {}
            for n in ev.notes:
                for g in graces.get(((n.part, n.voice), start + ev.onset), []):
                    found.setdefault(g.pitch, g)
            ev.graces = [found[p] for p in sorted(found, reverse=True)] if found else ev.graces


def _treble_bass(group: list[list[_Seg]]) -> list[list[list[_Seg]]]:
    staves: list[list[list[_Seg]]] = [[], []]
    for own in group:
        staves[0 if statistics.median(x.note.pitch for x in own) >= 60 else 1].append(own)
    return staves


def _doubles(low: list[_Seg], high: list[_Seg]) -> bool:
    """`low` repeats `high` in unison or octaves, in the same rhythm."""
    have = {(x.start, x.dur, x.note.pitch % 12) for x in high}
    hits = sum((x.start, x.dur, x.note.pitch % 12) in have for x in low)
    return hits >= DOUBLING * len(low)


def _layer_staff(mid: float, before: int | None, floors: tuple[int, ...] = LAYER_STAVES) -> int:
    """Staff of a layer by its middle pitch (`floors`: lowest middle pitch of each staff after
    the first), staying where it was when it is close."""
    staff = sum(mid < floor for floor in floors)
    if before is not None and staff != before:
        top = floors[before - 1] if before > 0 else 999
        bottom = floors[before] if before < len(floors) else -999
        if bottom - LAYER_STAY <= mid < top + LAYER_STAY:
            return before
    return staff


def _layer_units(lines: dict[Line, list[_Seg]], fam: dict[str, str]) -> list[list[_Seg]]:
    """The voices of a layered measure: lines of one family and rhythm, split where neighbours
    lie a fifth or more apart; octave doublings of a higher voice are left out, but the lowest
    voice (the bass) always stays. Highest first."""
    groups: dict[tuple, list[list[_Seg]]] = defaultdict(list)
    for line, own in lines.items():
        groups[(fam[line[0]], _rhythm(own))].append(own)
    units: list[list[_Seg]] = []
    for group in groups.values():
        group.sort(key=lambda own: -_mean_pitch(own))
        unit = list(group[0])
        for prev, own in pairwise(group):
            if _mean_pitch(prev) - _mean_pitch(own) >= LAYER_GAP:
                units.append(unit)
                unit = []
            unit.extend(own)
        units.append(unit)
    units.sort(key=lambda u: -_mean_pitch(u))
    kept: list[list[_Seg]] = []
    for k, unit in enumerate(units):
        if k == len(units) - 1 or not any(_doubles(unit, high) for high in kept):
            kept.append(unit)
    return kept


def _fit_voices(
    staves: list[list[list[_Seg]]], number: str, names: dict[Line, str], warnings: list[str]
) -> None:
    """Like `_fit_two_voices`, over any number of staves: a staff with three rhythms passes its
    group nearest a neighbour that has room, or loses its smallest inner group."""

    def groups(st: list[list[_Seg]]) -> dict[tuple, list[list[_Seg]]]:
        g: dict[tuple, list[list[_Seg]]] = defaultdict(list)
        for segs in st:
            g[_rhythm(segs)].append(segs)
        return g

    for k in range(len(staves)):
        while len(gk := groups(staves[k])) > 2:
            ordered = sorted(gk.values(), key=lambda g: -_mean_pitch([x for y in g for x in y]))
            moved = False
            for target, edge in ((k + 1, ordered[-1]), (k - 1, ordered[0])):
                if 0 <= target < len(staves):
                    other = groups(staves[target])
                    if len(other) < 2 or _rhythm(edge[0]) in other:
                        for segs in edge:
                            staves[k].remove(segs)
                            staves[target].append(segs)
                        moved = True
                        break
            if moved:
                continue
            victim = min(ordered[1:-1], key=lambda g: (len(g[0]), len(g)))
            for segs in victim:
                staves[k].remove(segs)
            who = ", ".join(sorted({names[segs[0].line] for segs in victim}))
            warnings.append(f"c.{number}: {who} left out (staff already has two rhythms)")


def _voices(st: list[list[_Seg]], keep_top: bool, clean: bool = True) -> list[list[Event]]:
    g: dict[tuple, list[_Seg]] = defaultdict(list)
    for segs in st:
        g[_rhythm(segs)].extend(segs)
    ordered = sorted(g.values(), key=lambda segs: -_mean_pitch(segs))
    voices = [_events(segs) for segs in ordered]
    if not clean:  # an instrument's own staves: as written
        return voices
    for ev in (e for v in voices for e in v):
        _clean_chord(ev, keep_top=keep_top)
    if len(voices) == 2:
        _uncross(voices[0], voices[1])
    return voices


def _grand_staves(
    segs: list[_Seg], number: str, names: dict[Line, str], warnings: list[str]
) -> list[list[list[Event]]]:
    """The two staves of a harp or piano. Each voice stays whole on the staff where most of it
    is written; notes the score writes on the other staff cross over there (`Note.staff`), as an
    arpeggio running from the left hand into the right one."""
    staves: list[list[list[_Seg]]] = [[], []]
    for own in _by_line(segs).values():
        low = sum(x.dur for x in own if x.note.staff >= 2)
        staves[1 if 2 * low > sum(x.dur for x in own) else 0].append(own)
    _fit_two_voices(staves, number, names, warnings)
    return [_voices(st, keep_top=(k == 0), clean=False) for k, st in enumerate(staves)]


def reduce_score(fs: FullScore, melody: list[Guess] | None = None) -> Reduction:
    melody = melody if melody is not None else guess_melody(fs)
    sounding = {n.part for n in fs.notes}
    grand = [p.id for p in fs.parts if p.staves >= 2 and not p.percussion and p.id in sounding]
    # a harp or piano keeps its own grand staff, so it is never the melody
    melody = [
        Guess(g.measure, NONE, g.margin, g.runner_up) if g.line[0] in grand else g for g in melody
    ]
    names = {}
    for p in fs.parts:
        voices = {n.voice for n in fs.notes if n.part == p.id}
        first = min(voices, default="1")
        for v in voices:
            names[(p.id, v)] = abbreviation(p.name) + ("" if v == first else " div.")
    segments = _segments(fs)
    grand_segs = [[x for x in segs if x.line[0] in grand] for segs in segments]
    segments = [[x for x in segs if x.line[0] not in grand] for segs in segments]
    graces: dict[tuple[Line, Fraction], list[Note]] = defaultdict(list)
    for n in fs.notes:
        if n.grace:
            graces[((n.part, n.voice), n.onset)].append(n)

    mode_of = modes(fs, melody, segments)
    fam = {p.id: family(p.name) for p in fs.parts}
    mel_segs: list[list[_Seg]] = []
    by_line: dict[Line, list[list[_Seg]]] = defaultdict(lambda: [[] for _ in fs.measures])
    for i, segs in enumerate(segments):
        if mode_of[i] != MELODY:
            mel_segs.append([])
            continue
        lead = melody[i].line
        before = melody[i - 1].line if i else NONE
        # a melody note held over the bar stays in the melody staff when nobody takes over
        mel = [
            s for s in segs if s.line == lead or (lead == NONE and s.tie_in and s.line == before)
        ]
        mel_ids = {id(s) for s in mel}
        mel_segs.append(mel)
        doubled = {(s.start, s.dur, s.note.pitch % 12) for s in mel}
        rest: dict[Line, list[_Seg]] = defaultdict(list)
        for s in segs:
            if id(s) not in mel_ids:
                rest[s.line].append(s)
        for line, own in rest.items():
            # a line that doubles the melody (unison or octave, same rhythm) is left out whole;
            # a few notes that meet the melody by chance stay, so the line is not cut up
            hits = sum((s.start, s.dur, s.note.pitch % 12) in doubled for s in own)
            if hits < DOUBLING * len(own):
                by_line[line][i].extend(own)

    staff_of = _assign_staves(by_line, len(fs.measures))
    warnings: list[str] = []
    measures: list[ReducedMeasure] = []
    prev_line, clef = NONE, "G"
    run_clef = _melody_clefs(fs, melody, mel_segs)
    layer_staff: dict[tuple[str, int], int] = {}
    tutti_staff: dict[Line, int] = {}
    layout = _block_layouts(segments, mode_of)
    no_tutti: list[list[list[Event]]] = [[], [], []]
    for i, m in enumerate(fs.measures):
        mode = mode_of[i]
        tutti: list[list[list[Event]]] = no_tutti
        if mode != MELODY:
            lines = _by_line(segments[i])
            staves: list[list[list[_Seg]]] = [[], [], [], []]
            keep = (True, False, True, False)
            if mode == BLOCKS and layout[i] == "two":
                upper, lower = _split_blocks(lines, fam)
                staves = _treble_bass(upper) + _treble_bass(lower)
                _fit_two_voices(staves[:2], m.number, names, warnings)
                _fit_two_voices(staves[2:], m.number, names, warnings)
            elif mode == BLOCKS and layout[i] == "one":
                staves = _treble_bass(list(lines.values())) + [[], []]
                _fit_two_voices(staves[:2], m.number, names, warnings)
            elif mode == BLOCKS:  # one group over three staves, each line staying on its staff
                three: list[list[list[_Seg]]] = [[], [], []]
                for line, own in lines.items():
                    mid = statistics.median(x.note.pitch for x in own)
                    tutti_staff[line] = _layer_staff(mid, tutti_staff.get(line), TUTTI_STAVES)
                    three[tutti_staff[line]].append(own)
                _fit_voices(three, m.number, names, warnings)
                tutti = [_voices(st, k == 0) for k, st in enumerate(three)]
            else:
                keep = (True, True, False, False)
                seen: dict[str, int] = defaultdict(int)
                for unit in _layer_units(lines, fam):
                    # a layer is known by its family and rank in it (the flutes' figure, the harp)
                    key = (fam[unit[0].line[0]], seen[fam[unit[0].line[0]]])
                    seen[key[0]] += 1
                    mid = statistics.median(x.note.pitch for x in unit)
                    layer_staff[key] = _layer_staff(mid, layer_staff.get(key))
                    staves[layer_staff[key]].append(unit)
                _fit_voices(staves, m.number, names, warnings)
            out = [_voices(st, keep[k]) for k, st in enumerate(staves)] + tutti
            for g in grand:
                gs = [x for x in grand_segs[i] if x.line[0] == g]
                out += _grand_staves(gs, m.number, names, warnings)
            _add_graces(out, graces, m.start)
            clefs = CLEFS[mode] + TUTTI_CLEFS + ("G", "F") * len(grand)
            measures.append(ReducedMeasure([], None, clef, out, mode, clefs, layout[i]))
            prev_line = NONE
            continue
        lead = melody[i].line
        mel_events = _events(mel_segs[i])
        for ev in mel_events:
            for n in ev.notes:
                ev.graces += graces.get(((n.part, n.voice), m.start + ev.onset), [])
        label = names.get(lead) if lead != NONE and lead != prev_line else None
        if lead != NONE:
            clef = run_clef[i]
        prev_line = lead

        staves = [[], []]
        for line, per_measure in by_line.items():
            if per_measure[i]:
                staves[staff_of[line][i]].append(per_measure[i])
        _fit_two_voices(staves, m.number, names, warnings)

        out_staves = [_voices(st, keep_top=(k == 0)) for k, st in enumerate(staves)] + [[], []]
        out_staves += tutti
        for g in grand:
            gs = [x for x in grand_segs[i] if x.line[0] == g]
            out_staves += _grand_staves(gs, m.number, names, warnings)
        _add_graces(out_staves, graces, m.start)
        clefs = CLEFS[MELODY] + TUTTI_CLEFS + ("G", "F") * len(grand)
        measures.append(ReducedMeasure(mel_events, label, clef, out_staves, MELODY, clefs))

    # an empty melody staff takes the clef of the tune that comes next, so no clef change sits
    # inside a hidden stretch (Verovio would show the staff for it)
    nxt = measures[-1].melody_clef if measures else "G"
    for rm in reversed(measures):
        if rm.mode == MELODY:
            nxt = rm.melody_clef
        else:
            rm.melody_clef = nxt
    _fix_ties(measures)
    _place_marks(fs, measures, len(grand))
    return Reduction(fs, measures, melody, warnings, [abbreviation(fs.part(g).name) for g in grand])


def _staff_parts(n_grand: int) -> list[int]:
    """The written part (1 piano A, 2 piano B, 3 tutti, 4+ harp/piano) of each reduction staff."""
    return [1, 1, 2, 2, 3, 3, 3] + [4 + k for k in range(n_grand) for _ in range(2)]


def _place_marks(fs: FullScore, measures: list[ReducedMeasure], n_grand: int) -> None:
    """Dynamics for each written part, taken from the instrument with most notes in it in that
    measure (the melody's from the instrument playing it), so a mark the whole orchestra shares
    is written once. A dynamic already in force is not repeated, and hairpins always close."""
    by_measure: dict[int, list] = defaultdict(list)
    for mk in fs.marks:
        by_measure[mk.measure].append(mk)
    owner = _staff_parts(n_grand)
    last: dict[int, str] = {}
    open_wedge: dict[int, bool] = defaultdict(bool)
    for i, (m, rm) in enumerate(zip(fs.measures, measures)):
        count: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for n in (n for ev in rm.melody for n in ev.notes):
            count[0][n.part] += 1
        for k, voices in enumerate(rm.staves):
            for n in (n for v in voices for ev in v for n in ev.notes):
                count[owner[k]][n.part] += 1
        written = sorted({0, *owner})
        for p in written:
            out: list[tuple[Fraction, str, str]] = []
            if not count[p]:
                if open_wedge[p]:  # the part stops: its hairpin ends with it
                    out.append((Fraction(0), "wedge", "stop"))
                    open_wedge[p] = False
                if out:
                    rm.marks[p] = out
                continue
            marked = defaultdict(int)
            for mk in by_measure[i]:
                marked[mk.part] += 1
            # most notes; on a tie, the one that writes most marks here
            source = max(count[p], key=lambda part: (count[p][part], marked[part], part))
            for mk in by_measure[i]:
                if mk.part != source:
                    continue
                at = mk.onset - m.start
                if mk.kind == "dynamic":
                    if last.get(p) == mk.value:
                        continue
                    last[p] = mk.value
                elif mk.kind == "wedge":
                    if (mk.value == "stop") != open_wedge[p]:
                        continue  # a start while one is open, or a stop with none open
                    open_wedge[p] = mk.value != "stop"
                out.append((at, mk.kind, mk.value))
            if out:
                rm.marks[p] = out
    for p, is_open in open_wedge.items():
        if is_open and measures:
            measures[-1].marks.setdefault(p, []).append((fs.measures[-1].length, "wedge", "stop"))


def _melody_clefs(fs: FullScore, melody: list[Guess], mel_segs: list[list[_Seg]]) -> list[str]:
    """One clef per run of measures where the same line has the melody."""
    clefs = ["G"] * len(fs.measures)
    i = 0
    while i < len(melody):
        j = i
        while j + 1 < len(melody) and melody[j + 1].line == melody[i].line:
            j += 1
        pitches = [s.note.pitch for k in range(i, j + 1) for s in mel_segs[k]]
        clef = "F" if pitches and statistics.median(pitches) < MELODY_BASS_CLEF else "G"
        for k in range(i, j + 1):
            clefs[k] = clef
        i = j + 1
    return clefs


def _streams(measures: list[ReducedMeasure]):
    """Each voice as one list of (measure index, event), across the whole piece."""
    yield [(i, ev) for i, m in enumerate(measures) for ev in m.melody]
    for k in range(len(measures[0].staves) if measures else 0):
        for v in (0, 1):
            yield [
                (i, ev)
                for i, m in enumerate(measures)
                if len(m.staves[k]) > v
                for ev in m.staves[k][v]
            ]


def _fix_ties(measures: list[ReducedMeasure]) -> None:
    """Keep a tie only where the next event of the same voice continues the same pitch."""
    for stream in _streams(measures):
        for (i, ev), (j, nxt) in zip(stream, [*stream[1:], (None, None)]):
            pitches = {n.pitch for n in ev.notes}
            ev.tie_out &= pitches
            joined = nxt is not None and (
                (j == i and nxt.onset == ev.end) or (j == i + 1 and nxt.onset == 0)
            )
            if joined:
                ev.tie_out &= {n.pitch for n in nxt.notes}
            else:
                ev.tie_out = set()
        for (_, prev), (_, ev) in zip([(None, None), *stream[:-1]], stream):
            ev.tie_in &= prev.tie_out if prev is not None else set()
