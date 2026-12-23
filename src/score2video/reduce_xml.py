"""Write a Reduction as MusicXML: a melody part over a two-staff piano part."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

from .orchestra import Note
from .reduce import Event, Reduction

DIVISIONS = 1680  # per quarter note: 64ths, and triplets, quintuplets, sextuplets, septuplets
_TYPES = [  # (quarter notes, type, dots), longest first
    (Fraction(4), "whole", 0),
    (Fraction(3), "half", 1),
    (Fraction(2), "half", 0),
    (Fraction(3, 2), "quarter", 1),
    (Fraction(1), "quarter", 0),
    (Fraction(3, 4), "eighth", 1),
    (Fraction(1, 2), "eighth", 0),
    (Fraction(3, 8), "16th", 1),
    (Fraction(1, 4), "16th", 0),
    (Fraction(1, 8), "32nd", 0),
]
_SHARPS = "FCGDAEB"
# playing instructions that belong to one instrument, not to the reduction
TECHNICAL = (
    "div",
    "unis",
    "détaché",
    "detache",
    "normal",
    "ord",
    "mudo",
    "sord",
    "pizz",
    "arco",
    "damp",
    "sul ",
    "tremolo",
    "trem.",
    "col legno",
    "a2",
    "a 2",
    "solo",
    "tutti",
    "muted",
    "open",
    "stopped",
    "harm",
)


OTTAVA_FLOOR = 72  # 8va only where every note of the measure is C5 or higher...
OTTAVA_PEAK = 86  # ...and something reaches D6 (three ledger lines): then it reads cleanly


def _ottava_flags(measures: list[list[Event]], allowed: list[bool]) -> list[bool]:
    flags = []
    for events, ok in zip(measures, allowed):
        ps = [n.pitch for ev in events for n in (*ev.notes, *ev.graces)]
        flags.append(ok and bool(ps) and min(ps) >= OTTAVA_FLOOR and max(ps) >= OTTAVA_PEAK)
    return flags


def _octave_shift(meas: ET.Element, kind: str, staff: int | None) -> None:
    d = _sub(meas, "direction", placement="above")
    _sub(_sub(d, "direction-type"), "octave-shift", type=kind, size=8, number=1)
    if staff:
        _sub(d, "staff", staff)


def tempo_words(words: list[str]) -> list[str]:
    return [w for w in words if not any(t in w.lower() for t in TECHNICAL)]


def _pieces(start: Fraction, dur: Fraction, bar: Fraction) -> list[tuple[Fraction, str, int]]:
    """Split a duration into notatable values, each starting where it reads well."""
    out = []
    pos, end = start, start + dur
    while pos < end:
        for value, kind, dots in _TYPES:
            if value > end - pos:
                continue
            grid = Fraction(1) if value >= 1 else value / (3 if dots else 1) * (2 if dots else 1)
            if value == bar or (value < bar and pos % min(grid, Fraction(1)) == 0):
                out.append((value, kind, dots))
                pos += value
                break
        else:  # odd remainder (tuplets are not handled yet): write it as a raw duration
            out.append((end - pos, "16th", 0))
            pos = end
    return out


def _key_alters(fifths: int) -> dict[str, int]:
    if fifths >= 0:
        return {s: 1 for s in _SHARPS[:fifths]}
    return {s: -1 for s in _SHARPS[::-1][:-fifths]}


def _sub(parent: ET.Element, tag: str, text: str | None = None, **attrs) -> ET.Element:
    el = ET.SubElement(parent, tag, {k.replace("_", "-"): str(v) for k, v in attrs.items()})
    if text is not None:
        el.text = str(text)
    return el


class _Accidentals:
    """Which accidentals to print in one staff of one measure."""

    def __init__(self, fifths: int):
        self.key = _key_alters(fifths)
        self.seen: dict[tuple[str, int], int] = {}

    def mark(self, n: Note, tied: bool) -> str | None:
        octave = (n.pitch - n.alter) // 12 - 1
        where = (n.step, octave)
        current = self.seen.get(where, self.key.get(n.step, 0))
        self.seen[where] = n.alter
        if tied or n.alter == current:
            return None
        return {-2: "flat-flat", -1: "flat", 0: "natural", 1: "sharp", 2: "double-sharp"}[n.alter]


def _pitch(el: ET.Element, n: Note) -> None:
    p = _sub(el, "pitch")
    _sub(p, "step", n.step)
    if n.alter:
        _sub(p, "alter", n.alter)
    _sub(p, "octave", (n.pitch - n.alter) // 12 - 1)


def _written(dur: Fraction, tup: tuple[int, int]) -> tuple[Fraction, str, int] | None:
    """The written value of a note `dur` long inside a tuplet (a triplet eighth is an eighth)."""
    w = dur * tup[0] / tup[1]
    return next(((v, kind, dots) for v, kind, dots in _TYPES if v == w), None)


def _tuplets(timeline: list[Event]) -> tuple[list, list[bool], list[bool]]:
    """Tuplet of each event (None outside one), and where each bracket starts and stops.

    A rest between tuplet notes that no plain value can write joins the tuplet. A bracket closes
    when its notes fill `normal` of its shortest written value (3 triplet eighths: a quarter)."""
    tups: list = []
    for ev in timeline:
        kinds = {n.tuplet for n in ev.notes}
        tup = kinds.pop() if len(kinds) == 1 else None
        tups.append(tup if tup and _written(ev.dur, tup) else None)
    for k, ev in enumerate(timeline):
        if not ev.notes and _written(ev.dur, (1, 1)) is None:
            for j in (k - 1, k + 1):
                if 0 <= j < len(timeline) and tups[j] and _written(ev.dur, tups[j]):
                    tups[k] = tups[j]
                    break
    starts, stops = [False] * len(timeline), [False] * len(timeline)
    open_at, acc, shortest = None, Fraction(0), None
    for k, (ev, tup) in enumerate(zip(timeline, tups)):
        if open_at is not None and tup != tups[open_at]:
            stops[k - 1], open_at = True, None
        if tup is None:
            continue
        if open_at is None:
            starts[k], open_at, acc, shortest = True, k, Fraction(0), None
        acc += ev.dur
        value = _written(ev.dur, tup)[0]
        shortest = value if shortest is None else min(shortest, value)
        if acc >= tup[1] * shortest:  # 3 triplet eighths: 1 quarter = 2 eighths
            stops[k], open_at = True, None
    if open_at is not None:
        stops[len(timeline) - 1] = True
    return tups, starts, stops


def _write_voice(
    meas: ET.Element,
    events: list[Event],
    bar: Fraction,
    voice: int,
    staff: int | None,
    stem: str | None,
    acc: _Accidentals,
    fermatas: set[Fraction],
    hide_rests: bool,
    beat_group: Fraction = Fraction(1),
    cross: bool = False,
) -> None:
    """`cross`: an instrument's own grand staff, where each note goes on the staff the score
    gives it (`Note.staff`), even inside a voice that lives on the other one."""
    written: list[tuple[Fraction, Fraction, str, list[ET.Element]]] = []
    pos = Fraction(0)
    timeline: list[Event] = []
    for ev in events:
        if ev.onset > pos:
            timeline.append(Event(pos, ev.onset - pos, []))
        timeline.append(ev)
        pos = ev.end
    if pos < bar:
        timeline.append(Event(pos, bar - pos, []))
    only_rests = all(not ev.notes for ev in timeline)
    if only_rests:
        timeline = [Event(Fraction(0), bar, [])]

    tups, t_start, t_stop = _tuplets(timeline)
    for t_k, ev in enumerate(timeline):
        tup = tups[t_k]
        for g in ev.graces:
            el = _sub(meas, "note")
            _sub(el, "grace", slash="yes")
            _pitch(el, g)
            _sub(el, "voice", voice)
            _sub(el, "type", "eighth")
            mark = acc.mark(g, False)
            if mark:
                _sub(el, "accidental", mark)
            if staff:
                _sub(el, "staff", staff)
        if only_rests:
            pieces = [(bar, "whole", 0)]
        elif tup:
            pieces = [(ev.dur, *_written(ev.dur, tup)[1:])]
        else:
            pieces = _pieces(ev.onset, ev.dur, bar)
        at = ev.onset
        for k, (value, kind, dots) in enumerate(pieces):
            first, last = k == 0, k == len(pieces) - 1
            chord = ev.notes or [None]
            els: list[ET.Element] = []
            written.append((at, value, kind if ev.notes else "rest", els))
            for c, n in enumerate(chord):
                attrs = {}
                if n is None and hide_rests and not only_rests:
                    attrs["print-object"] = "no"
                el = _sub(meas, "note", **attrs)
                els.append(el)
                if c > 0:
                    _sub(el, "chord")
                if n is None:
                    _sub(el, "rest", measure="yes") if only_rests else _sub(el, "rest")
                else:
                    _pitch(el, n)
                _sub(el, "duration", int(value * DIVISIONS))
                tie_start = n is not None and (not last or n.pitch in ev.tie_out)
                tie_stop = n is not None and (not first or n.pitch in ev.tie_in)
                if tie_stop:
                    _sub(el, "tie", type="stop")
                if tie_start:
                    _sub(el, "tie", type="start")
                _sub(el, "voice", voice)
                if not (only_rests and n is None):
                    _sub(el, "type", kind)
                    for _ in range(dots):
                        _sub(el, "dot")
                if n is not None:
                    mark = acc.mark(n, tie_stop)
                    if mark:
                        _sub(el, "accidental", mark)
                if tup:
                    tm = _sub(el, "time-modification")
                    _sub(tm, "actual-notes", tup[0])
                    _sub(tm, "normal-notes", tup[1])
                if stem and n is not None:
                    _sub(el, "stem", stem)
                if staff:
                    _sub(el, "staff", n.staff if cross and n is not None else staff)
                notations = None
                bracket = tup and c == 0 and (t_start[t_k] or t_stop[t_k])
                if tie_stop or tie_start or bracket or (first and c == 0 and at in fermatas):
                    notations = _sub(el, "notations")
                    if bracket and t_start[t_k]:
                        _sub(notations, "tuplet", type="start", bracket="yes")
                    if bracket and t_stop[t_k]:
                        _sub(notations, "tuplet", type="stop")
                    if tie_stop:
                        _sub(notations, "tied", type="stop")
                    if tie_start:
                        _sub(notations, "tied", type="start")
                    if first and c == 0 and at in fermatas and voice in (1, 5):
                        _sub(notations, "fermata", type="upright")
            at += value
    _beam(written, beat_group)


_FLAGS = {"eighth": 1, "16th": 2, "32nd": 3}


def beat_group(time: tuple[int, int]) -> Fraction:
    """How much music one beam may span: two beats in 2/4 and 4/4, a dotted quarter in 6/8,
    9/8 and 12/8, one beat otherwise."""
    beats, unit = time
    if unit == 8 and beats % 3 == 0:
        return Fraction(3, 2)
    if unit == 4 and beats in (2, 4):
        return Fraction(2)
    return Fraction(4, unit)


def _beam(written: list[tuple[Fraction, Fraction, str, list[ET.Element]]], span: Fraction) -> None:
    """Beam runs of eighths and shorter that sit inside one beat group, with no rest between."""
    groups: list[list[tuple[Fraction, Fraction, str, list[ET.Element]]]] = []
    for item in written:
        at, _, kind, _ = item
        prev = groups[-1][-1] if groups and groups[-1] else None
        joins = (
            kind in _FLAGS
            and prev is not None
            and prev[0] + prev[1] == at
            and prev[0] // span == at // span
        )
        if joins:
            groups[-1].append(item)
        else:
            groups.append([item] if kind in _FLAGS else [])
    for group in groups:
        if len(group) < 2:
            continue
        levels = [_FLAGS[kind] for _, _, kind, _ in group]
        for i, (_, _, _, els) in enumerate(group):
            marks = []
            for level in range(1, max(levels) + 1):
                if levels[i] < level:
                    continue
                before = i > 0 and levels[i - 1] >= level
                after = i + 1 < len(group) and levels[i + 1] >= level
                if before and after:
                    marks.append((level, "continue"))
                elif before:
                    marks.append((level, "end"))
                elif after:
                    marks.append((level, "begin"))
                else:
                    marks.append((level, "backward hook" if i else "forward hook"))
            el = els[0]  # only on the chord's first note: Verovio drops chords beamed per note
            where = next((k for k, child in enumerate(el) if child.tag == "notations"), len(el))
            for j, (level, kind) in enumerate(marks):
                beam = ET.Element("beam", number=str(level))
                beam.text = kind
                el.insert(where + j, beam)


def _marks(meas: ET.Element, marks: list[tuple[Fraction, str, str]], staff: int | None) -> None:
    """Dynamics, hairpins and expression words under the part's first staff, each placed at its
    position in the measure (written before the measure's notes, with an offset)."""
    for at, kind, value in marks:
        d = _sub(meas, "direction", placement="below")
        dt = _sub(d, "direction-type")
        if kind == "dynamic":
            dyn = _sub(dt, "dynamics")
            if value.isalpha() and set(value) <= set("pmfsrzn"):
                _sub(dyn, value)
            else:
                _sub(dyn, "other-dynamics", value)
        elif kind == "wedge":
            _sub(dt, "wedge", type=value, number=1)
        else:
            _sub(dt, "words", value, font_style="italic")
        if at:
            _sub(d, "offset", int(at * DIVISIONS))
        if staff:
            _sub(d, "staff", staff)


def _attributes(meas, fifths, time, clefs, staves=None):
    attr = _sub(meas, "attributes")
    _sub(attr, "divisions", DIVISIONS)
    key = _sub(attr, "key")
    _sub(key, "fifths", fifths)
    t = _sub(attr, "time")
    _sub(t, "beats", time[0])
    _sub(t, "beat-type", time[1])
    if staves:
        _sub(attr, "staves", staves)
    for number, (sign, line) in clefs:
        c = _sub(attr, "clef", number=number) if number else _sub(attr, "clef")
        _sub(c, "sign", sign)
        _sub(c, "line", line)


def write_musicxml(red: Reduction, path: str | Path, title: str | None = None) -> None:
    fs = red.score
    root = ET.Element("score-partwise", version="4.0")
    if title:
        _sub(_sub(root, "work"), "work-title", title)
    plist = _sub(root, "part-list")
    names = ["Melodia", "Redução", "Redução II", "Tutti", *red.grand]
    sizes = [2, 2, 3] + [2] * len(red.grand)  # staves of each part after the melody
    offsets = [sum(sizes[:k]) for k in range(len(sizes))]
    for k, name in enumerate(names):
        sp = _sub(plist, "score-part", id=f"P{k + 1}")
        _sub(sp, "part-name", name)

    mel = _sub(root, "part", id="P1")
    pianos = [_sub(root, "part", id=f"P{k + 2}") for k in range(len(names) - 1)]
    piano_clefs: list[tuple[str, ...] | None] = [None] * len(pianos)
    clef = None
    mel_8va = _ottava_flags(
        [rm.melody for rm in red.measures], [rm.melody_clef == "G" for rm in red.measures]
    )
    top_8va = _ottava_flags(
        [[ev for v in rm.staves[0] for ev in v] for rm in red.measures],
        [True] * len(red.measures),
    )
    last = len(red.measures) - 1
    for i, (m, rm) in enumerate(zip(fs.measures, red.measures)):
        first = i == 0
        changed_time = first or m.time != fs.measures[i - 1].time
        changed_key = first or m.key != fs.measures[i - 1].key
        fermatas = {f - m.start for f in fs.fermatas if m.start <= f < m.start + m.length}

        # melody part
        mm = _sub(mel, "measure", number=m.number)
        if not first and rm.mode != red.measures[i - 1].mode:
            _sub(mm, "print", new_system="yes")  # each mode on systems of its own
        if changed_time or changed_key or rm.melody_clef != clef:
            line = 2 if rm.melody_clef == "G" else 4
            if changed_time or changed_key:
                _attributes(mm, m.key, m.time, [(None, (rm.melody_clef, line))])
            else:
                c = _sub(_sub(mm, "attributes"), "clef")
                _sub(c, "sign", rm.melody_clef)
                _sub(c, "line", line)
            clef = rm.melody_clef
        words = tempo_words(m.words)
        if m.tempo or words:
            d = _sub(mm, "direction", placement="above")
            for w in words or [""]:
                if w:
                    _sub(_sub(d, "direction-type"), "words", w, font_style="italic")
            if not words:
                _sub(_sub(d, "direction-type"), "words", "")
            if m.tempo:
                _sub(d, "sound", tempo=round(m.tempo, 2))
        if rm.label:
            d = _sub(mm, "direction", placement="above")
            _sub(_sub(d, "direction-type"), "words", rm.label, font_style="italic")
        _marks(mm, rm.marks.get(0, []), None)
        if mel_8va[i] and (first or not mel_8va[i - 1]):
            _octave_shift(mm, "down", None)
        _write_voice(
            mm,
            rm.melody,
            m.length,
            1,
            None,
            None,
            _Accidentals(m.key),
            fermatas,
            False,
            beat_group(m.time),
        )
        if mel_8va[i] and (i == last or not mel_8va[i + 1]):
            _octave_shift(mm, "stop", None)

        # the reduction's parts: piano A, piano B, the tutti's three staves, then each harp/piano
        for p, pno in enumerate(pianos):
            pm = _sub(pno, "measure", number=m.number)
            lo, hi = offsets[p], offsets[p] + sizes[p]
            clefs = rm.clefs[lo:hi]
            pairs = [(k + 1, (c, 2 if c == "G" else 4)) for k, c in enumerate(clefs)]
            if changed_time or changed_key:
                _attributes(pm, m.key, m.time, pairs, staves=sizes[p])
            elif clefs != piano_clefs[p]:
                attr = _sub(pm, "attributes")
                for number, (sign, line) in pairs:
                    c = _sub(attr, "clef", number=number)
                    _sub(c, "sign", sign)
                    _sub(c, "line", line)
            piano_clefs[p] = clefs
            _marks(pm, rm.marks.get(p + 1, []), 1)
            if p == 0 and top_8va[i] and (first or not top_8va[i - 1]):
                _octave_shift(pm, "down", 1)
            for k, voices in enumerate(rm.staves[lo:hi]):
                acc = _Accidentals(m.key)
                voices = [v for v in voices if any(ev.notes for ev in v)]
                two = len(voices) == 2
                plan = voices or [[]]
                for v, events in enumerate(plan):
                    if pm.find("note") is not None:
                        _sub(pm, "backup").append(_dur(m.length))
                    stem = ("up" if v == 0 else "down") if two else None
                    _write_voice(
                        pm,
                        events,
                        m.length,
                        1 + 4 * k + v,
                        k + 1,
                        stem,
                        acc,
                        fermatas,
                        v == 1,
                        beat_group(m.time),
                        cross=p >= 3,
                    )
                if p == 0 and k == 0 and top_8va[i] and (i == last or not top_8va[i + 1]):
                    _octave_shift(pm, "stop", 1)
    ET.indent(root)
    xml = ET.tostring(root, encoding="unicode")
    Path(path).write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
        '"http://www.musicxml.org/dtds/partwise.dtd">\n' + xml,
        encoding="utf-8",
    )


def _dur(value: Fraction) -> ET.Element:
    el = ET.Element("duration")
    el.text = str(int(value * DIVISIONS))
    return el


def write_mei(musicxml: str | Path, mei: str | Path) -> None:
    """Convert to MEI and mark the score so Verovio hides staves that are empty in a system.

    Render it with Verovio's `condense: encoded` (score2video does): the melody staff disappears
    where nobody has the tune, and the piano where only the melody plays.
    """
    import verovio

    tk = verovio.toolkit()
    if not tk.loadFile(str(musicxml)):
        raise ValueError(f"Verovio could not read {musicxml}")
    text = re.sub(r"<scoreDef\b", '<scoreDef optimize="true"', tk.getMEI(), count=1)
    Path(mei).write_text(text, encoding="utf-8")


# resvg does not carry text-anchor from a nested tspan, so titles would start at the centre
_CENTRED = re.compile(r'(<text[^>]*?)(>\s*<tspan[^>]*text-anchor="middle")')


def write_pdf(musicxml: str | Path, pdf: str | Path, dpi: int = 150) -> int:
    """Engrave a MusicXML or MEI file on A4 pages with Verovio and save them as a PDF for review.

    Every measure is numbered so a review can point at bars. Returns the number of pages.
    """
    import io

    import resvg_py
    import verovio
    from PIL import Image

    from .frames import _plain_unicode_glyphs

    width = round(210 / 25.4 * dpi)
    tk = verovio.toolkit()
    tk.setOptions(
        {
            "pageWidth": 2100,
            "pageHeight": 2970,
            "scale": 40,
            "mnumInterval": 1,
            "footer": "none",
            "header": "none",
            "condense": "auto",
            "condenseFirstPage": True,
            "systemDivider": "none",
            "breaks": "smart",  # keep the reduction's breaks (a new system where the mode changes)
            "breaksSmartSb": 0.0,
        }
    )
    if not tk.loadFile(str(musicxml)):
        raise ValueError(f"Verovio could not read {musicxml}")
    pages = []
    for n in range(1, tk.getPageCount() + 1):
        svg = _CENTRED.sub(r'\1 text-anchor="middle"\2', _plain_unicode_glyphs(tk.renderToSVG(n)))
        png = resvg_py.svg_to_bytes(svg_string=svg, width=width)
        img = Image.open(io.BytesIO(bytes(png))).convert("RGBA")
        page = Image.new("RGB", img.size, "white")
        page.paste(img, mask=img.getchannel("A"))
        pages.append(page)
    pages[0].save(pdf, save_all=True, append_images=pages[1:], resolution=dpi)
    return len(pages)
