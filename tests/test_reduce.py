import xml.etree.ElementTree as ET
from fractions import Fraction as F
from itertools import pairwise

from score2video.melody import Guess
from score2video.orchestra import FullScore, Measure, Note, Part
from score2video.reduce import Event, _clean_chord, reduce_score
from score2video.reduce_xml import write_musicxml

_NAMES = [("C", 0), ("D", -1), ("D", 0), ("E", -1), ("E", 0), ("F", 0)]
_NAMES += [("G", -1), ("G", 0), ("A", -1), ("A", 0), ("B", -1), ("B", 0)]

PARTS = [
    Part("P1", "Violins 1", False),
    Part("P2", "Violins 2", False),
    Part("P3", "Violas", False),
    Part("P4", "Violoncellos", False),
]


def _n(part, m, beat, dur, pitch):
    step, alter = _NAMES[pitch % 12]
    return Note(part, "1", m, F(beat), F(dur), pitch, step=step, alter=alter)


def _score(notes, measures=1):
    ms = [Measure(str(i + 1), F(4 * i), F(4), (4, 4), key=-3) for i in range(measures)]
    for n in notes:
        n.onset += ms[n.measure].start
    return FullScore(PARTS, ms, notes)


def _melody(fs, line=("P1", "1")):
    return [Guess(i, line, 1.0, ("", "")) for i in range(len(fs.measures))]


def test_a_line_crossing_middle_c_stays_on_one_staff():
    # Violin 1 has the tune; the viola runs down D4..D3 in eighths under the cello's half notes.
    notes = [_n("P1", 0, b, 1, p) for b, p in zip(range(4), (79, 77, 75, 74))]
    notes += [
        _n("P3", 0, F(k, 2), F(1, 2), p) for k, p in enumerate((62, 60, 58, 56, 55, 53, 51, 50))
    ]
    notes += [_n("P4", 0, 0, 2, 58), _n("P4", 0, 2, 2, 55)]
    fs = _score(notes)
    red = reduce_score(fs, _melody(fs))
    staves = red.measures[0].staves
    where = {
        n.part: k for k, voices in enumerate(staves) for v in voices for ev in v for n in ev.notes
    }
    viola = [
        n
        for k, voices in enumerate(staves)
        for v in voices
        for ev in v
        for n in ev.notes
        if n.part == "P3"
    ]
    assert len(viola) == 8  # nothing cut out of the run
    assert where["P3"] == where["P4"] == 1


def test_octave_doubling_of_the_melody_is_left_out():
    tune = (72, 74, 75, 77)
    notes = [_n("P1", 0, b, 1, p) for b, p in zip(range(4), tune)]
    notes += [_n("P2", 0, b, 1, p - 12) for b, p in zip(range(4), tune)]  # octave below
    notes += [_n("P4", 0, 0, 4, 48)]
    fs = _score(notes)
    red = reduce_score(fs, _melody(fs))
    parts = {
        n.part for voices in red.measures[0].staves for v in voices for ev in v for n in ev.notes
    }
    assert parts == {"P4"}


def test_chords_lose_seconds_and_keep_three_notes():
    notes = [_n("P1", 0, 0, 1, p) for p in (72, 70, 67, 64, 60)]
    ev = Event(F(0), F(1), notes)
    _clean_chord(ev, keep_top=True)
    pitches = [n.pitch for n in ev.notes]
    assert len(pitches) <= 3 and pitches[0] == 72 and pitches[-1] == 60
    assert all(a - b > 2 for a, b in pairwise(pitches))


def test_musicxml_measures_add_up(tmp_path):
    notes = [_n("P1", m, b, 1, 72 + b) for m in range(2) for b in range(4)]
    notes += [_n("P3", 0, 0, 6, 55)]  # tied over the bar
    notes += [_n("P4", m, 0, 3, 43) for m in range(2)]
    fs = _score(notes, measures=2)
    out = tmp_path / "r.musicxml"
    write_musicxml(reduce_score(fs, _melody(fs)), out)
    root = ET.parse(out).getroot()
    for part in root.findall("part"):
        for meas in part.findall("measure"):
            per_voice: dict[str, int] = {}
            for n in meas.findall("note"):
                if n.find("chord") is None and n.find("grace") is None:
                    v = n.findtext("voice")
                    per_voice[v] = per_voice.get(v, 0) + int(n.findtext("duration"))
            assert set(per_voice.values()) == {4 * 24}, (part.get("id"), meas.get("number"))
    ties = root.findall(".//tied")
    assert {t.get("type") for t in ties} == {"start", "stop"}


def test_ottava_only_where_it_reads_cleanly(tmp_path):
    high = [_n("P2", 0, b, 1, p) for b, p in zip(range(4), (86, 88, 91, 86))]  # D6..G6
    low = [_n("P2", 1, b, 1, p) for b, p in zip(range(4), (86, 88, 60, 86))]  # with a C4
    fs = _score([_n("P1", m, 0, 4, 60) for m in range(2)] + high + low, measures=2)
    out = tmp_path / "r.musicxml"
    write_musicxml(reduce_score(fs, _melody(fs)), out)
    shifts = [
        (m.get("number"), o.get("type"))
        for m in ET.parse(out).getroot().findall("part")[1].findall("measure")
        for o in m.iter("octave-shift")
    ]
    assert shifts == [("1", "down"), ("1", "stop")]


def test_mei_marks_staves_that_may_hide(tmp_path):
    from score2video.reduce_xml import write_mei

    notes = [_n("P1", 0, b, 1, 72 + b) for b in range(4)] + [_n("P4", 0, 0, 4, 48)]
    fs = _score(notes)
    xml, mei = tmp_path / "r.musicxml", tmp_path / "r.mei"
    write_musicxml(reduce_score(fs, _melody(fs)), xml)
    write_mei(xml, mei)
    assert 'optimize="true"' in mei.read_text()


def test_eighths_are_beamed_by_half_measure(tmp_path):
    run = [_n("P1", 0, F(k, 2), F(1, 2), 60 + k) for k in range(8)]
    fs = _score(run + [_n("P4", 0, 0, 4, 48)])
    out = tmp_path / "r.musicxml"
    write_musicxml(reduce_score(fs, _melody(fs)), out)
    melody = ET.parse(out).getroot().find("part").find("measure")
    beams = [n.findtext("beam") for n in melody.findall("note")]
    assert beams == ["begin", "continue", "continue", "end"] * 2


def test_rests_get_a_layer_of_their_own():
    """Rests are revealed on their own start time, so they are kept apart from the notes."""
    from score2video.cinematic import split_svg

    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg"><g class="system"><g class="measure">'
        '<g class="staff"><path d="M0 0"/><g class="layer"><g class="note" id="n"><path d="M1 1"/>'
        '</g><g class="rest" id="r"><path d="M2 2"/></g></g></g></g></g></svg>'
    )
    static, ink, rests = split_svg(svg, rests_apart=True)
    assert 'id="r"' in rests and 'id="r"' not in ink and 'id="r"' not in static
    assert 'id="n"' in ink and 'id="n"' not in rests
    _, ink_with_rests = split_svg(svg)
    assert 'id="r"' in ink_with_rests


def test_beamed_chords_keep_every_attack(tmp_path):
    """Beams on every note of a chord made Verovio drop notes on import."""
    import verovio

    thirds = [_n("P1", 0, F(k, 2), F(1, 2), 72 + k) for k in range(8)]
    thirds += [_n("P1", 0, F(k, 2), F(1, 2), 68 + k) for k in range(8)]
    fs = _score(thirds + [_n("P4", 0, 0, 4, 48)])
    out = tmp_path / "r.musicxml"
    write_musicxml(reduce_score(fs, _melody(fs, ("P4", "1"))), out)
    tk = verovio.toolkit()
    verovio.enableLog(verovio.LOG_ERROR)
    tk.loadFile(str(out))
    attacks = [e for e in tk.renderToTimemap({}) if e.get("on")]
    assert len(attacks) == 8
