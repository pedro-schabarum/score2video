import xml.etree.ElementTree as ET
from fractions import Fraction as F
from itertools import pairwise

from score2video.melody import NONE, Guess
from score2video.orchestra import FullScore, Measure, Note, Part
from score2video.reduce import Event, _clean_chord, reduce_score
from score2video.reduce_xml import DIVISIONS, write_musicxml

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
            assert set(per_voice.values()) == {4 * DIVISIONS}, (part.get("id"), meas.get("number"))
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


def _chorale(measures=2):
    """Four string lines in one rhythm, violins high and the low strings far below."""
    notes = []
    for m in range(measures):
        for b in range(4):
            notes += [_n("P1", m, b, 1, 79 - b), _n("P2", m, b, 1, 75 - b)]
            notes += [_n("P3", m, b, 1, 55 - b), _n("P4", m, b, 1, 43 - b)]
    return _score(notes, measures)


def test_a_chorale_has_no_melody_and_splits_in_two_systems():
    from score2video.reduce import BLOCKS

    fs = _chorale()
    red = reduce_score(fs, _melody(fs))  # even when violin 1 is guessed as the melody
    for rm in red.measures:
        assert rm.mode == BLOCKS and not rm.melody and rm.label is None
        where = {
            n.part: k
            for k, voices in enumerate(rm.staves)
            for v in voices
            for ev in v
            for n in ev.notes
        }
        assert where["P1"] in (0, 1) and where["P2"] in (0, 1)  # piano A: the violins
        assert where["P3"] in (2, 3) and where["P4"] in (2, 3)  # piano B: viola and cello


def test_a_tune_over_a_held_chord_keeps_its_melody():
    from score2video.reduce import MELODY

    notes = [_n("P1", m, b, 1, 79 - b) for m in range(2) for b in range(4)]
    notes += [_n(p, m, 0, 4, pitch) for m in range(2) for p, pitch in (("P2", 67), ("P3", 60))]
    fs = _score(notes, 2)
    red = reduce_score(fs, _melody(fs))
    assert [rm.mode for rm in red.measures] == [MELODY, MELODY]
    assert all(rm.melody for rm in red.measures)


LAYER_PARTS = [
    Part(f"P{k + 1}", name, False)
    for k, name in enumerate(
        ["Flute 1", "Flute 2", "Oboe", "Clarinet", "Bassoon", "Horn 1", "Horn 2", "Trumpet"]
        + ["Trombone", "Tuba", "Harp", "Violins 1", "Violins 2", "Violoncellos"]
    )
]


def _climax(measures=2):
    """Woodwinds in a sixteenth figure (flutes in thirds, oboe and clarinet an octave lower),
    harp in eighths, brass in half notes, strings held: four layers at once."""
    notes = []
    for m in range(measures):
        for k in range(16):
            b, step = F(k, 4), -(k % 4)
            for part, pitch in (("P1", 89), ("P2", 86), ("P3", 77), ("P4", 74)):
                notes.append(_n(part, m, b, F(1, 4), pitch + step))
        notes += [_n("P5", m, b, 1, 46) for b in range(4)]
        notes += [_n("P11", m, F(k, 2), F(1, 2), 50 + 4 * (k % 4)) for k in range(8)]
        for part, pitch in (("P6", 67), ("P7", 63), ("P8", 70), ("P9", 58), ("P10", 46)):
            notes += [_n(part, m, 0, 2, pitch), _n(part, m, 2, 2, pitch + 2)]
        for part, pitch in (("P12", 82), ("P13", 79), ("P14", 50)):
            notes.append(_n(part, m, 0, 4, pitch))
    ms = [Measure(str(i + 1), F(4 * i), F(4), (4, 4), key=-3) for i in range(measures)]
    for n in notes:
        n.onset += ms[n.measure].start
    return FullScore(LAYER_PARTS, ms, notes)


def test_the_climax_is_an_expanded_piano_by_register():
    from score2video.reduce import LAYERS

    fs = _climax()
    red = reduce_score(fs, _melody(fs))
    for rm in red.measures:
        assert rm.mode == LAYERS and not rm.melody
        assert rm.clefs[:4] == ("G", "G", "F", "F")
        played = {n.part for voices in rm.staves for v in voices for ev in v for n in ev.notes}
        assert {"P1", "P2"} <= played  # the flutes' figure, in thirds
        assert not {"P3", "P4"} & played  # its octave below is a doubling: left out
        assert "P11" in played  # the harp keeps its own figure
        used = [
            k for k, voices in enumerate(rm.staves) if any(ev.notes for v in voices for ev in v)
        ]
        assert len(used) >= 3
        for voices in rm.staves:
            assert len(voices) <= 2


def test_each_mode_starts_a_new_system(tmp_path):
    fs = _chorale(4)
    melody = _melody(fs)
    notes = [n for n in fs.notes if n.measure < 2 or n.part == "P1"]  # then the violin alone
    fs = FullScore(fs.parts, fs.measures, notes)
    out = tmp_path / "r.musicxml"
    write_musicxml(reduce_score(fs, melody), out)
    root = ET.parse(out).getroot()
    assert [p.get("id") for p in root.findall("part")] == ["P1", "P2", "P3", "P4"]
    breaks = [
        m.get("number") for m in root.find("part").findall("measure") if m.find("print") is not None
    ]
    assert breaks == ["3"]


def test_a_harp_keeps_a_grand_staff_of_its_own(tmp_path):
    parts = [*PARTS[:2], Part("P9", "Harp", False, staves=2)]
    notes = [_n("P1", 0, b, 1, 79 - b) for b in range(4)]  # violin 1: the tune
    notes += [_n("P2", 0, 0, 4, 67)]
    # one harp voice running up from the left hand into the right one
    for k, pitch in enumerate((43, 47, 50, 55, 59, 62, 67, 71)):
        n = _n("P9", 0, F(k, 2), F(1, 2), pitch)
        n.staff = 1 if pitch >= 60 else 2
        notes.append(n)
    ms = [Measure("1", F(0), F(4), (4, 4), key=-3)]
    fs = FullScore(parts, ms, notes)
    harp_melody = [Guess(0, ("P9", "1"), 1.0, ("", ""))]  # even if guessed as the melody
    red = reduce_score(fs, harp_melody)
    rm = red.measures[0]
    assert red.grand == ["Hp."] and not rm.melody
    reduction = {n.part for st in rm.staves[:4] for v in st for ev in v for n in ev.notes}
    harp = [n for st in rm.staves[4:] for v in st for ev in v for n in ev.notes]
    assert "P9" not in reduction and len(harp) == 8
    out = tmp_path / "r.musicxml"
    write_musicxml(red, out)
    root = ET.parse(out).getroot()
    hp = root.findall("part")[-1]
    staffs = [int(n.findtext("staff")) for n in hp.iter("note") if n.find("pitch") is not None]
    assert staffs == [2, 2, 2, 2, 2, 1, 1, 1]  # the score's staves, in one voice
    assert {n.findtext("voice") for n in hp.iter("note") if n.find("pitch") is not None} == {"5"}


def test_tuplets_are_written_as_tuplets(tmp_path):
    notes = []
    for k, pitch in enumerate((72, 74, 76)):  # a triplet of eighths on beat 1
        n = _n("P1", 0, F(k, 3), F(1, 3), pitch)
        n.tuplet = (3, 2)
        notes.append(n)
    notes += [_n("P1", 0, 1, 3, 77)]
    for k in range(5):  # a quintuplet of sixteenths on beat 1, in the cello
        n = _n("P4", 0, F(k, 5), F(1, 5), 43 + k)
        n.tuplet = (5, 4)
        notes.append(n)
    notes += [_n("P4", 0, 1, 3, 48)]
    fs = _score(notes)
    out = tmp_path / "r.musicxml"
    write_musicxml(reduce_score(fs, _melody(fs)), out)
    root = ET.parse(out).getroot()
    tm = [
        (n.findtext("time-modification/actual-notes"), n.findtext("type"))
        for n in root.iter("note")
        if n.find("time-modification") is not None
    ]
    assert tm == [("3", "eighth")] * 3 + [("5", "16th")] * 5
    assert [t.get("type") for t in root.iter("tuplet")] == ["start", "stop", "start", "stop"]


def _tutti(measures=2):
    """Thirteen lines in one rhythm, doubled in octaves from C2 up to C5 with no gap."""
    parts = [Part(f"P{k + 1}", f"Violins {k + 1}", False) for k in range(13)]
    pitches = (72, 70, 69, 67, 65, 62, 60, 57, 55, 52, 48, 43, 36)
    notes = [
        _n(f"P{k + 1}", m, b, 1, p - b % 2)
        for m in range(measures)
        for b in range(4)
        for k, p in enumerate(pitches)
    ]
    ms = [Measure(str(i + 1), F(4 * i), F(4), (4, 4), key=-3) for i in range(measures)]
    for n in notes:
        n.onset += ms[n.measure].start
    return FullScore(parts, ms, notes)


def test_one_group_over_three_octaves_is_one_system_of_three_staves():
    from score2video.reduce import BLOCKS

    fs = _tutti()
    red = reduce_score(fs, _melody(fs))
    for rm in red.measures:
        assert rm.mode == BLOCKS and rm.layout == "three"
        assert not any(ev.notes for st in rm.staves[:4] for v in st for ev in v)  # pianos empty
        used = [k for k in range(4, 7) if any(ev.notes for v in rm.staves[k] for ev in v)]
        assert used == [4, 5, 6]


def test_two_groups_an_octave_apart_stay_two_systems():
    fs = _chorale()
    red = reduce_score(fs, _melody(fs))
    assert {rm.layout for rm in red.measures} == {"two"}


def test_basses_doubling_the_cellos_do_not_make_a_second_group():
    # A held string chord (Cantiga c.17): the cellos move under it and the basses double them
    # an octave below. One group, so not two systems.
    parts = PARTS + [Part("P5", "Contrabasses", False)]
    notes = []
    for m in range(2):
        notes += [_n("P1", m, 0, 4, 63), _n("P2", m, 0, 4, 60), _n("P3", m, 0, 4, 55)]
        notes += [_n("P4", m, 0, 3, 48), _n("P4", m, 3, 1, 55)]
        notes += [_n("P5", m, 0, 3, 36), _n("P5", m, 3, 1, 43)]
    ms = [Measure(str(i + 1), F(4 * i), F(4), (4, 4), key=-3) for i in range(2)]
    for n in notes:
        n.onset += ms[n.measure].start
    fs = FullScore(parts, ms, notes)
    red = reduce_score(fs, _melody(fs, line=NONE))
    assert "two" not in {rm.layout for rm in red.measures}


def test_grace_notes_are_kept_in_every_staff():
    fs = _climax()
    for m in range(2):  # an acciaccatura before the oboe's first note (a doubling, left out)
        g = _n("P3", m, 0, 0, 79)
        g.grace = True
        fs.notes.append(g)
        g2 = _n("P1", m, 0, 0, 91)  # and before the flute's, which stays in the reduction
        g2.grace = True
        g2.onset += fs.measures[m].start
        fs.notes.append(g2)
        g.onset += fs.measures[m].start
    red = reduce_score(fs, _melody(fs))
    graces = [
        g.pitch
        for rm in red.measures
        for st in rm.staves
        for v in st
        for ev in v
        for g in ev.graces
    ]
    assert graces.count(91) == 2


def test_render_keeps_the_reductions_system_breaks(tmp_path):
    import verovio

    from score2video.reduce_xml import write_mei
    from score2video.score import _engrave

    fs = _chorale(4)
    notes = [n for n in fs.notes if n.measure < 2 or n.part == "P1"]
    fs = FullScore(fs.parts, fs.measures, notes)
    xml, mei = tmp_path / "r.musicxml", tmp_path / "r.mei"
    write_musicxml(reduce_score(fs, _melody(fs)), xml)
    write_mei(xml, mei)
    tk = _engrave(mei, 1920, 1080, 80, None)
    assert isinstance(tk, verovio.toolkit)
    assert tk.getOptions()["breaks"] == "smart"
    assert tk.getOptions()["breaksSmartSb"] == 0.0


def test_a_reduction_in_the_video_has_one_system_per_screen(tmp_path):
    from score2video.layout import parse_page
    from score2video.reduce_xml import write_mei
    from score2video.score import load_score

    fs = _chorale(12)  # blocks, then the violin alone: short systems that could share a screen
    notes = [n for n in fs.notes if n.measure < 6 or n.part == "P1"]
    fs = FullScore(fs.parts, fs.measures, notes)
    xml, mei = tmp_path / "r.musicxml", tmp_path / "r.mei"
    write_musicxml(reduce_score(fs, _melody(fs)), xml)
    write_mei(xml, mei)
    score = load_score(mei, systems_per_page=1)
    assert all(len(parse_page(svg).systems) == 1 for svg in score.pages)
    assert len(score.measure_ids) == 12


def test_dynamics_are_written_once_per_part(tmp_path):
    from score2video.orchestra import Mark

    notes = [_n("P1", m, b, 1, 79 - b) for m in range(2) for b in range(4)]
    notes += [_n(p, m, 0, 4, pitch) for m in range(2) for p, pitch in (("P2", 67), ("P3", 60))]
    fs = _score(notes, 2)
    fs.marks = [
        Mark("P1", F(0), "dynamic", "mf", 0),  # the tune
        Mark("P2", F(0), "dynamic", "p", 0),  # the accompaniment, in both parts
        Mark("P3", F(0), "dynamic", "p", 0),
        Mark("P2", F(2), "wedge", "crescendo", 0),
        Mark("P2", F(4), "dynamic", "p", 1),  # already in force: not repeated
        Mark("P2", F(6), "wedge", "stop", 1),
    ]
    red = reduce_score(fs, _melody(fs))
    assert red.measures[0].marks[0] == [(F(0), "dynamic", "mf")]
    assert red.measures[0].marks[1] == [(F(0), "dynamic", "p"), (F(2), "wedge", "crescendo")]
    assert red.measures[1].marks[1] == [(F(2), "wedge", "stop")]
    out = tmp_path / "r.musicxml"
    write_musicxml(red, out)
    root = ET.parse(out).getroot()
    assert [d.tag for d in root.iter("dynamics") for d in d] == ["mf", "p"]
    assert [w.get("type") for w in root.iter("wedge")] == ["crescendo", "stop"]


def test_a_hairpin_closes_when_its_part_stops():
    from score2video.orchestra import Mark

    notes = [_n("P1", m, b, 1, 79 - b) for m in range(2) for b in range(4)]
    notes += [_n("P2", 0, 0, 4, 67)]  # the accompaniment stops after measure 1
    fs = _score(notes, 2)
    fs.marks = [Mark("P2", F(1), "wedge", "diminuendo", 0)]
    red = reduce_score(fs, _melody(fs))
    assert red.measures[1].marks[1] == [(F(0), "wedge", "stop")]


def test_a_block_split_does_not_strand_one_line_from_its_section():
    from score2video.reduce import _by_line, _segments, _split_blocks

    parts = [Part("P1", "Flute", False), Part("P2", "Oboe", False), Part("P3", "Clarinet", False)]
    parts += [Part("P4", "Bassoon", False)]
    notes = [_n("P1", 0, 0, 4, 81)]  # the flute holds high...
    for b in range(4):  # ...over the rest of the woodwinds, a tenth and more below
        notes += [_n("P2", 0, b, 1, 65 + b), _n("P3", 0, b, 1, 62 + b), _n("P4", 0, b, 1, 50 + b)]
    ms = [Measure("1", F(0), F(4), (4, 4), key=-3)]
    fs = FullScore(parts, ms, notes)
    fam = {p.id: "woodwinds" for p in parts}
    upper, lower = _split_blocks(_by_line(_segments(fs)[0]), fam)
    assert lower == [] and len(upper) == 4  # one group: the woodwinds stay together
    upper, lower = _split_blocks(_by_line(_segments(fs)[0]))  # without families: the jump wins
    assert len(upper) == 1
