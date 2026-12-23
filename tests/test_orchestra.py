from fractions import Fraction

from score2video.orchestra import load_full_score, midi_name

# Two measures, three parts: a clarinet in B-flat (written D5 sounds C5), strings in two voices
# with a backup, a chord and a tie across the bar, and a timpani part that must be ignored.
XML = """<?xml version="1.0" encoding="UTF-8"?>
<score-partwise version="4.0">
  <part-list>
    <score-part id="P1"><part-name>Clarinet</part-name></score-part>
    <score-part id="P2"><part-name>Violins 1</part-name></score-part>
    <score-part id="P3"><part-name>Timpani</part-name></score-part>
  </part-list>
  <part id="P1">
    <measure number="1">
      <attributes><divisions>2</divisions><time><beats>2</beats><beat-type>4</beat-type></time>
        <transpose><diatonic>-1</diatonic><chromatic>-2</chromatic></transpose></attributes>
      <direction><direction-type><words>rit.</words></direction-type><sound tempo="60"/></direction>
      <note><grace/><pitch><step>E</step><octave>5</octave></pitch><voice>1</voice></note>
      <note><pitch><step>D</step><octave>5</octave></pitch><duration>4</duration><voice>1</voice></note>
    </measure>
    <measure number="2">
      <note><rest/><duration>4</duration><voice>1</voice></note>
    </measure>
  </part>
  <part id="P2">
    <measure number="1">
      <attributes><divisions>1</divisions></attributes>
      <note><pitch><step>G</step><octave>4</octave></pitch><duration>1</duration><voice>1</voice></note>
      <note><pitch><step>B</step><alter>-1</alter><octave>4</octave></pitch><duration>1</duration>
        <tie type="start"/><voice>1</voice></note>
      <note><chord/><pitch><step>D</step><octave>5</octave></pitch><duration>1</duration><voice>1</voice></note>
      <backup><duration>2</duration></backup>
      <note><pitch><step>C</step><octave>4</octave></pitch><duration>2</duration><voice>2</voice></note>
    </measure>
    <measure number="2">
      <note><pitch><step>B</step><alter>-1</alter><octave>4</octave></pitch><duration>1</duration>
        <tie type="stop"/><voice>1</voice><notations><fermata/></notations></note>
      <note><rest/><duration>1</duration><voice>1</voice></note>
    </measure>
  </part>
  <part id="P3">
    <measure number="1">
      <attributes><divisions>1</divisions></attributes>
      <note><pitch><step>C</step><octave>3</octave></pitch><duration>2</duration><voice>1</voice></note>
    </measure>
    <measure number="2"><note><rest/><duration>2</duration><voice>1</voice></note></measure>
  </part>
</score-partwise>
"""


def _load(tmp_path):
    path = tmp_path / "s.musicxml"
    path.write_text(XML, encoding="utf-8")
    return load_full_score(path)


def test_parts_and_measures(tmp_path):
    fs = _load(tmp_path)
    assert [p.percussion for p in fs.parts] == [False, False, True]
    assert [m.start for m in fs.measures] == [0, 2]
    m1, m2 = fs.measures
    assert m1.tempo == 60 and m1.words == ["rit."] and m2.fermata


def test_sounding_pitch_ties_chords_voices(tmp_path):
    fs = _load(tmp_path)
    cl = [n for n in fs.notes if n.part == "P1"]
    assert [(midi_name(n.pitch), n.grace) for n in cl] == [("D5", True), ("C5", False)]
    vn = sorted(
        (
            (n.voice, float(n.onset), float(n.dur), midi_name(n.pitch))
            for n in fs.notes
            if n.part == "P2"
        ),
    )
    assert vn == [
        ("1", 0.0, 1.0, "G4"),
        ("1", 1.0, 1.0, "D5"),
        ("1", 1.0, 2.0, "Bb4"),  # tied over the bar into one note
        ("2", 0.0, 2.0, "C4"),
    ]
    assert not [n for n in fs.notes if n.part == "P3"]  # percussion dropped
    assert all(isinstance(n.onset, Fraction) for n in fs.notes)


def test_a_part_name_escaped_twice_is_read_plain(tmp_path):
    xml = """<?xml version="1.0"?>
<score-partwise><part-list><score-part id="P1"><part-name>F Horn 1 &amp;amp; 3</part-name>
</score-part></part-list><part id="P1"><measure number="1"><attributes><divisions>1</divisions>
<time><beats>4</beats><beat-type>4</beat-type></time></attributes><note><pitch><step>C</step>
<octave>4</octave></pitch><duration>4</duration><voice>1</voice></note></measure></part>
</score-partwise>"""
    path = tmp_path / "s.musicxml"
    path.write_text(xml, encoding="utf-8")
    assert load_full_score(path).parts[0].name == "F Horn 1 & 3"
