from fractions import Fraction as F

from score2video.melody import NONE, _figuration, guess_melody
from score2video.orchestra import FullScore, Measure, Note, Part


def _score(notes):
    parts = [Part("P1", "Flute", False), Part("P2", "Oboe", False), Part("P3", "Cello", False)]
    measures = [Measure(str(i + 1), F(4 * i), F(4), (4, 4)) for i in range(3)]
    for n in notes:
        n.onset += measures[n.measure].start
    return FullScore(parts, measures, notes)


def _n(part, m, beat, dur, pitch):
    return Note(part, "1", m, F(beat), F(dur), pitch)


def test_theme_under_a_held_high_note():
    # Flute holds a high note for three measures while the oboe plays the tune below it;
    # the cello holds a bass note. The highest line is not the melody.
    notes = [_n("P1", m, 0, 4, 84) for m in range(3)]
    notes += [_n("P3", m, 0, 4, 48) for m in range(3)]
    for m in range(3):
        notes += [_n("P2", m, b, 1, p) for b, p in zip(range(4), (72, 74, 75, 74))]
    guesses = guess_melody(_score(notes))
    assert [g.line for g in guesses] == [("P2", "1")] * 3


def test_held_chords_have_no_melody():
    notes = [_n(p, m, 0, 4, pitch) for m in range(3) for p, pitch in (("P1", 72), ("P3", 48))]
    assert all(g.line == NONE for g in guess_melody(_score(notes)))


def test_scale_runs_are_figuration():
    run = [Note("P1", "1", 0, F(i, 2), F(1, 2), 60 + i) for i in range(6)]
    tune = [Note("P1", "1", 0, F(i, 2), F(1, 2), p) for i, p in enumerate((60, 62, 60, 64, 62, 60))]
    assert _figuration(run) and not _figuration(tune)
