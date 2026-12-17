"""Guess which line carries the melody, measure by measure, in a full score.

There is no single rule for "the melody": the highest note often is not it (themes run under held
notes and pedals). So each line of each measure gets a score from a few musical cues, and a
Viterbi pass picks a path through the measures that prefers to stay with the same instrument.
The margin between the best and the second-best line says how sure the guess is; low-margin
measures are the ones to ask the composer about.

A "line" is one MusicXML voice of one part: ("P8", "2") is the second divisi of the violins.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from itertools import pairwise

from .orchestra import FullScore, Note

Line = tuple[str, str]  # (part id, voice)
NONE: Line = ("", "")  # no melody in this measure (pedals, held chords, silence)

SWITCH = 0.8  # cost of handing the melody to another line
TO_NONE = 0.3  # cost of entering or leaving a measure without melody


@dataclass
class Guess:
    measure: int
    line: Line  # NONE when the measure has no melody
    margin: float  # score gap to the best alternative in this measure (low = unsure)
    runner_up: Line


@dataclass
class _Stats:
    attacks: int
    pitches: int
    top: int
    bottom: int
    rhythm: tuple[Fraction, ...]
    figuration: bool
    pedal: bool  # a single note held past the end of the measure


RUN = 5  # notes in a row that make a scale run


def _figuration(notes: list[Note]) -> bool:
    """Five or more equal short notes in a row moving one way: a scale run, not a tune."""
    run, direction = 1, 0
    for a, b in pairwise(notes):
        step = (b.pitch > a.pitch) - (b.pitch < a.pitch)
        joined = a.dur == b.dur <= Fraction(1, 2) and b.onset == a.end and step != 0
        if joined and (run == 1 or step == direction):
            run += 1
        else:
            run = 2 if joined else 1
        direction = step
        if run >= RUN:
            return True
    return False


def _measure_stats(fs: FullScore) -> list[dict[Line, _Stats]]:
    by: list[dict[Line, list[Note]]] = [defaultdict(list) for _ in fs.measures]
    for n in fs.notes:
        if not n.grace:
            by[n.measure][(n.part, n.voice)].append(n)
    out = []
    for i, lines in enumerate(by):
        start = fs.measures[i].start
        stats = {}
        for line, ns in lines.items():
            ns.sort(key=lambda n: (n.onset, -n.pitch))
            stats[line] = _Stats(
                attacks=len({n.onset for n in ns}),
                pitches=len({n.pitch for n in ns}),
                top=max(n.pitch for n in ns),
                bottom=min(n.pitch for n in ns),
                rhythm=tuple(sorted({n.onset - start for n in ns})),
                figuration=_figuration(ns),
                pedal=len(ns) == 1 and ns[0].end > start + fs.measures[i].length,
            )
        out.append(stats)
    return out


def _sounding(fs: FullScore) -> list[set[Line]]:
    """Lines that have a note sounding at some point of each measure (held notes included)."""
    out: list[set[Line]] = [set() for _ in fs.measures]
    starts = [m.start for m in fs.measures]
    for n in fs.notes:
        i = n.measure
        while i < len(starts) and starts[i] < max(n.end, n.onset + Fraction(1, 64)):
            out[i].add((n.part, n.voice))
            i += 1
    return out


def _scores(fs: FullScore) -> list[dict[Line, float]]:
    stats = _measure_stats(fs)
    sounding = _sounding(fs)
    result = []
    for i, st in enumerate(stats):
        scores: dict[Line, float] = {}
        movers = [ln for ln, s in st.items() if s.attacks >= 2]
        max_att = max((s.attacks for s in st.values()), default=0)
        top = max((s.top for s in st.values()), default=0)
        bottom = min((s.bottom for s in st.values()), default=0)
        layers: dict[tuple, int] = defaultdict(int)
        for s in st.values():
            layers[s.rhythm] += 1
        chorale = len(layers) == 1 and len(st) > 1
        for ln, s in st.items():
            if s.attacks == 0:
                continue
            v = s.attacks / max_att + 0.15 * min(s.pitches, 4)
            if s.attacks >= 2 and movers == [ln]:
                v += 2.0  # the only line that moves
            entered = i > 0 and ln not in sounding[i - 1]
            if entered and s.attacks >= 2:
                v += 0.7
            if s.figuration:
                v -= 1.5
            if s.pedal:
                v -= 1.0
            v -= 0.3 * (layers[s.rhythm] - 1)  # doubled in rhythm by other lines
            if s.top == top:
                v += 1.0 if chorale and max_att >= 2 else 0.4
            if s.bottom == bottom and len(st) > 1:
                v -= 0.8  # the bass line
            scores[ln] = v
        held = max_att <= 1
        scores[NONE] = (1.6 if len(st) > 1 else 0.8) if held else 0.0
        if not st:
            scores[NONE] = 2.0
        result.append(scores)
    return result


def guess_melody(fs: FullScore) -> list[Guess]:
    scores = _scores(fs)
    if not scores:
        return []
    # Viterbi over measures; states are the lines present in each measure plus NONE.
    best: dict[Line, float] = dict(scores[0])
    back: list[dict[Line, Line]] = [{}]
    for sc in scores[1:]:
        nxt, bp = {}, {}
        for ln, v in sc.items():
            cands = []
            for prev, pv in best.items():
                if prev == ln:
                    cost = 0.0
                elif NONE in (prev, ln):
                    cost = TO_NONE
                else:
                    cost = SWITCH
                cands.append((pv - cost, prev))
            pv, prev = max(cands)
            nxt[ln] = pv + v
            bp[ln] = prev
        best = nxt
        back.append(bp)
    path = [max(best, key=best.get)]
    for bp in reversed(back[1:]):
        path.append(bp[path[-1]])
    path.reverse()

    guesses = []
    for i, (ln, sc) in enumerate(zip(path, scores)):
        others = sorted(((v, o) for o, v in sc.items() if o != ln), reverse=True)
        runner = others[0][1] if others else NONE
        margin = sc[ln] - others[0][0] if others else 9.0
        guesses.append(Guess(i, ln, round(margin, 2), runner))
    return guesses
