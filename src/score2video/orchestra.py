"""Read a MusicXML full score into plain note events, for analysis and reduction.

Everything here works in sounding pitch (MIDI numbers) and in quarter notes from the start of
the piece. Transposing instruments are brought to concert pitch with their <transpose> element,
and tied notes are merged into a single event.
"""

from __future__ import annotations

import html
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

_STEP = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_STEPS = "CDEFGAB"
PERCUSSION_WORDS = ("timpani", "cymbal", "drum", "percussion", "triangle", "gong", "tam")


@dataclass
class Note:
    part: str  # part id, e.g. "P8"
    voice: str  # MusicXML voice inside the part ("1", "2"...)
    measure: int  # index of the measure where the note starts (0-based)
    onset: Fraction  # quarter notes from the start of the piece
    dur: Fraction  # quarter notes, ties merged; 0 for grace notes
    pitch: int  # sounding MIDI number
    grace: bool = False
    tuplet: tuple[int, int] | None = None  # (actual, normal), e.g. (3, 2) for a triplet
    step: str = ""  # spelling of the sounding pitch, e.g. ("E", -1) for E-flat
    alter: int = 0
    staff: int = 1  # staff of the part it is written on (2 = a harp's or piano's left hand)

    @property
    def end(self) -> Fraction:
        return self.onset + self.dur


EXPRESSION = (
    "cresc",
    "dim",
    "decresc",
    "morendo",
    "smorz",
    "calando",
    "perdendosi",
    "subito",
    "sub.",
    "dolce",
    "espr",
)  # words that belong with an instrument's dynamics, not with the tempo at the top


@dataclass
class Mark:
    """A dynamic, a hairpin or an expression word, as one part writes it."""

    part: str
    onset: Fraction  # quarter notes from the start of the piece
    kind: str  # "dynamic" (value: "f", "pp", "sfz"...), "wedge" ("crescendo", "diminuendo",
    # "stop") or "words" ("cresc.", "dim."...)
    value: str
    measure: int = 0


@dataclass
class Measure:
    number: str  # as printed in the score
    start: Fraction
    length: Fraction  # actual length (what the parts fill), in quarter notes
    time: tuple[int, int]
    tempo: float | None = None  # quarter-note BPM set at the start of this measure, if any
    words: list[str] = field(default_factory=list)  # rit., a tempo, dolce...
    fermata: bool = False
    key: int = 0  # key signature in fifths (negative = flats)


@dataclass
class Part:
    id: str
    name: str
    percussion: bool
    staves: int = 1  # 2 for a harp or a piano, written on a grand staff


@dataclass
class FullScore:
    parts: list[Part]
    measures: list[Measure]
    notes: list[Note]
    fermatas: set[Fraction] = field(default_factory=set)  # onsets of notes/rests with a fermata
    marks: list[Mark] = field(default_factory=list)  # dynamics, hairpins, expression words

    def part(self, pid: str) -> Part:
        return next(p for p in self.parts if p.id == pid)


def _sounding(pitch: ET.Element, octave_shift: int, diatonic: int, chromatic: int):
    """MIDI number and spelling (step, alter) of a written pitch, transposed to concert pitch."""
    step = pitch.findtext("step")
    alter = round(float(pitch.findtext("alter") or 0))
    octave = int(pitch.findtext("octave")) + octave_shift
    midi = 12 * (octave + 1) + _STEP[step] + alter + chromatic
    index = _STEPS.index(step) + diatonic
    sounding_octave = octave + index // 7
    new_step = _STEPS[index % 7]
    natural = 12 * (sounding_octave + 1) + _STEP[new_step]
    return midi, new_step, midi - natural


def _is_percussion(name: str, part_el: ET.Element) -> bool:
    if any(w in name.lower() for w in PERCUSSION_WORDS):
        return True
    return any(c.findtext("sign") == "percussion" for c in part_el.iter("clef"))


def load_full_score(path: str | Path) -> FullScore:
    root = ET.parse(path).getroot()
    if root.tag != "score-partwise":
        raise ValueError("only partwise MusicXML is supported")

    names = {
        # MuseScore escapes "&" twice ("Horn 1 &amp;amp; 3"): undo the leftover entity
        sp.get("id"): html.unescape((sp.findtext("part-name") or sp.get("id")).strip())
        for sp in root.iter("score-part")
    }
    part_els = root.findall("part")
    parts = [Part(p.get("id"), names.get(p.get("id"), p.get("id")), False) for p in part_els]
    for part, el in zip(parts, part_els):
        part.percussion = _is_percussion(part.name, el)
        part.staves = max([int(x.text) for x in el.iter("staves") if x.text] or [1])

    # Measure grid from the first part (all parts of a partwise score share it).
    measures: list[Measure] = []
    time = (4, 4)
    pos = Fraction(0)
    for m in part_els[0].findall("measure"):
        ts = m.find("attributes/time")
        if ts is not None and ts.findtext("beats"):
            time = (int(ts.findtext("beats")), int(ts.findtext("beat-type")))
        measures.append(Measure(m.get("number"), pos, Fraction(0), time))
        pos += Fraction(4 * time[0], time[1])  # provisional, fixed below

    lengths = [Fraction(0)] * len(measures)
    notes: list[Note] = []
    fermatas: set[tuple[int, Fraction]] = set()
    marks: list[Mark] = []
    for part, el in zip(parts, part_els):
        divisions = 1
        chromatic = diatonic = 0
        octave_shift = 0
        open_ties: dict[tuple[str, int], Note] = {}
        for mi, m in enumerate(el.findall("measure")):
            cursor = Fraction(0)
            longest = Fraction(0)
            last_onset = Fraction(0)
            for item in m:
                if item.tag == "attributes":
                    if item.findtext("divisions"):
                        divisions = int(item.findtext("divisions"))
                    tr = item.find("transpose")
                    if tr is not None:
                        chromatic = int(tr.findtext("chromatic") or 0)
                        diatonic = int(tr.findtext("diatonic") or 0)
                        octave_shift = int(tr.findtext("octave-change") or 0)
                elif item.tag == "backup":
                    cursor -= Fraction(int(item.findtext("duration")), divisions)
                elif item.tag == "forward":
                    cursor += Fraction(int(item.findtext("duration")), divisions)
                    longest = max(longest, cursor)
                elif item.tag == "direction" and not part.percussion:
                    at = cursor + Fraction(int(item.findtext("offset") or 0), divisions)
                    for dt in item.findall("direction-type"):
                        for ch in dt:
                            if ch.tag == "dynamics" and len(ch):
                                value = "".join(x.tag for x in ch if x.tag != "other-dynamics")
                                marks.append(Mark(part.id, at, "dynamic", value, mi))
                            elif ch.tag == "wedge" and ch.get("type") in WEDGES:
                                marks.append(Mark(part.id, at, "wedge", ch.get("type"), mi))
                            elif ch.tag == "words" and _expression(ch.text):
                                marks.append(Mark(part.id, at, "words", ch.text.strip(), mi))
                elif item.tag == "note":
                    grace = item.find("grace") is not None
                    dur = (
                        Fraction(0)
                        if grace
                        else Fraction(int(item.findtext("duration") or 0), divisions)
                    )
                    if item.find("chord") is not None:
                        onset = last_onset
                    else:
                        onset = cursor
                        cursor += dur
                        longest = max(longest, cursor)
                    last_onset = onset
                    if item.find("notations/fermata") is not None:
                        fermatas.add((mi, onset))
                    pitch = item.find("pitch")
                    if pitch is None or part.percussion:
                        continue  # rests, unpitched notes
                    tm = item.find("time-modification")
                    tup = (
                        (int(tm.findtext("actual-notes")), int(tm.findtext("normal-notes")))
                        if tm is not None
                        else None
                    )
                    midi, step, alter = _sounding(pitch, octave_shift, diatonic, chromatic)
                    voice = item.findtext("voice") or "1"
                    ties = {t.get("type") for t in item.findall("tie")}
                    key = (voice, midi)
                    if "stop" in ties and key in open_ties and not grace:
                        prev = open_ties.pop(key)
                        prev.dur += dur
                        if "start" in ties:
                            open_ties[key] = prev
                        continue
                    note = Note(part.id, voice, mi, onset, dur, midi, grace, tup, step, alter)
                    note.staff = int(item.findtext("staff") or 1)
                    # absolute onset is set after the measure starts are known
                    notes.append(note)
                    if "start" in ties and not grace:
                        open_ties[key] = note
            lengths[mi] = max(lengths[mi], longest)

    # Real measure starts (pickups and irregular measures are as long as their content).
    pos = Fraction(0)
    for m, length in zip(measures, lengths):
        nominal = Fraction(4 * m.time[0], m.time[1])
        m.start = pos
        m.length = length if length > 0 else nominal
        pos += m.length
    for n in notes:
        n.onset += measures[n.measure].start
    for mk in marks:
        mk.onset += measures[mk.measure].start

    _read_directions(part_els, measures)
    notes.sort(key=lambda n: (n.onset, -n.pitch))
    held = {measures[mi].start + at for mi, at in fermatas}
    marks.sort(key=lambda mk: (mk.onset, mk.part))
    return FullScore(parts, measures, notes, held, marks)


WEDGES = ("crescendo", "diminuendo", "stop")


def _expression(text: str | None) -> bool:
    low = (text or "").strip().lower()
    return bool(low) and any(low.startswith(w) for w in EXPRESSION)


def _read_directions(part_els: list[ET.Element], measures: list[Measure]) -> None:
    for el in part_els:
        for mi, m in enumerate(el.findall("measure")):
            meas = measures[mi]
            for snd in m.iter("sound"):
                if snd.get("tempo") and meas.tempo is None:
                    meas.tempo = float(snd.get("tempo"))
            for w in m.iter("words"):
                text = (w.text or "").strip()
                if text and not _expression(text) and text not in meas.words:
                    meas.words.append(text)
            if m.find(".//fermata") is not None:
                meas.fermata = True
    key = 0
    for mi, m in enumerate(part_els[0].findall("measure")):
        fifths = m.findtext("attributes/key/fifths")
        if fifths is not None:
            key = int(fifths)
        measures[mi].key = key


def midi_name(p: int) -> str:
    names = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]
    return f"{names[p % 12]}{p // 12 - 1}"
