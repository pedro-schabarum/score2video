"""Generate a fast two-staff test piece (presto.musicxml) and a matching synthesised presto.wav.

Sixteenth-note arpeggios at quarter = 200 over a walking bass: a score that is crowded and quick,
so that a layout with only a few measures per screen flips pages every few seconds.
No dependencies beyond the standard library.  Usage: python examples/make_presto.py [outdir]
"""

import math
import struct
import sys
import wave
from pathlib import Path

TEMPO = 200  # quarter notes per minute
SEMITONE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}

# (step, alter, octave); chords last two measures each: Cm Fm G Cm, repeated four times
CHORDS = {
    "Cm": {
        "rh": [("C", 0, 5), ("E", -1, 5), ("G", 0, 5), ("C", 0, 6)],
        "lh": [("C", 0, 3), ("G", 0, 3)],
    },
    "Fm": {
        "rh": [("F", 0, 5), ("A", -1, 5), ("C", 0, 6), ("F", 0, 6)],
        "lh": [("F", 0, 2), ("C", 0, 3)],
    },
    "G": {
        "rh": [("G", 0, 4), ("B", 0, 4), ("D", 0, 5), ("G", 0, 5)],
        "lh": [("G", 0, 2), ("D", 0, 3)],
    },
}
PROGRESSION = ["Cm", "Cm", "Fm", "Fm", "G", "G", "Cm", "Cm"] * 4  # 32 measures
BEAT_PATTERNS = [(0, 1, 2, 3), (2, 1, 0, 1), (0, 2, 1, 3), (3, 2, 1, 2)]


def midi(note):
    step, alter, octave = note
    return 12 * (octave + 1) + SEMITONE[step] + alter


def note_xml(note, duration, kind, staff, voice, beams=None):
    step, alter, octave = note
    alter_xml = f"<alter>{alter}</alter>" if alter else ""
    beam_xml = "".join(f'<beam number="{n}">{b}</beam>' for n, b in (beams or []))
    return (
        f"<note><pitch><step>{step}</step>{alter_xml}<octave>{octave}</octave></pitch>"
        f"<duration>{duration}</duration><voice>{voice}</voice><type>{kind}</type>"
        f"<staff>{staff}</staff>{beam_xml}</note>"
    )


def build():
    measures, events = [], []  # events: (start_beat, length_beats, midi)
    for i, name in enumerate(PROGRESSION):
        chord = CHORDS[name]
        rh = []
        for beat in range(4):
            pattern = BEAT_PATTERNS[(i + beat) % 4]
            for k, idx in enumerate(pattern):
                position = ["begin", "continue", "continue", "end"][k]
                rh.append(
                    note_xml(chord["rh"][idx], 1, "16th", 1, 1, [(1, position), (2, position)])
                )
                events.append((i * 4 + beat + k / 4, 0.25, midi(chord["rh"][idx])))
        lh = []
        for beat in range(4):
            note = chord["lh"][beat % 2]
            lh.append(note_xml(note, 4, "quarter", 2, 2))
            events.append((i * 4 + beat, 1.0, midi(note)))
        attributes = ""
        if i == 0:
            attributes = (
                "<attributes><divisions>4</divisions>"
                "<key><fifths>-3</fifths><mode>minor</mode></key>"
                "<time><beats>4</beats><beat-type>4</beat-type></time><staves>2</staves>"
                '<clef number="1"><sign>G</sign><line>2</line></clef>'
                '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
                '<direction placement="above"><direction-type><metronome>'
                f"<beat-unit>quarter</beat-unit><per-minute>{TEMPO}</per-minute></metronome>"
                f'</direction-type><sound tempo="{TEMPO}"/></direction>'
            )
        measures.append(
            f'<measure number="{i + 1}">{attributes}{"".join(rh)}'
            f"<backup><duration>16</duration></backup>{''.join(lh)}</measure>"
        )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<score-partwise version="3.1"><work><work-title>Presto (test piece)</work-title></work>'
        '<identification><creator type="composer">score2video</creator></identification>'
        '<part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>'
        f'<part id="P1">{"".join(measures)}</part></score-partwise>'
    )
    return xml, events


def synthesise(events, path, rate=22050):
    seconds_per_beat = 60 / TEMPO
    total = max(s + l for s, l, _ in events) * seconds_per_beat + 1.0
    samples = [0.0] * int(total * rate)
    for start, length, pitch in events:
        freq = 440 * 2 ** ((pitch - 69) / 12)
        first = int(start * seconds_per_beat * rate)
        count = int((length * seconds_per_beat + 0.25) * rate)
        for n in range(count):
            t = n / rate
            envelope = min(t / 0.004, 1.0) * math.exp(-t * 7)
            value = math.sin(2 * math.pi * freq * t) + 0.3 * math.sin(4 * math.pi * freq * t)
            if first + n < len(samples):
                samples[first + n] += 0.11 * envelope * value
    peak = max(1.0, max(abs(v) for v in samples))
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(b"".join(struct.pack("<h", int(32000 * v / peak)) for v in samples))


if __name__ == "__main__":
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent)
    xml, events = build()
    (folder / "presto.musicxml").write_text(xml, encoding="utf-8")
    synthesise(events, folder / "presto.wav")
    print(f"wrote {folder / 'presto.musicxml'} and {folder / 'presto.wav'}")
