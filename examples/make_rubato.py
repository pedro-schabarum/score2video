"""Generate a test piece whose recording does not follow the written tempo (rubato.musicxml + .wav).

The score is written at a steady quarter = 72, with "accel.", "rit." and two fermatas marked. The
synthesised audio is *played* that way: it speeds up, slows down, holds a chord for three extra
seconds in measure 12 and slows again before a held final chord. Verovio's timemap ignores all of
that, so the video is out of step unless the anchors are found: try

    python examples/make_rubato.py
    score2video sync examples/rubato.musicxml examples/rubato.wav -o rubato.anchors.json
    score2video render examples/rubato.musicxml examples/rubato.wav --anchors rubato.anchors.json

`PERFORMANCE` and `performed_time()` describe how the audio was played, so tests can check what the
automatic sync recovers.  Standard library only.  Usage: python examples/make_rubato.py [outdir]
"""

import math
import struct
import sys
import wave
from pathlib import Path

WRITTEN_TEMPO = 72  # quarter notes per minute, as written in the score
SEMITONE = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}

# How it is played: (from beat, to beat, quarter = bpm at start, bpm at end); tempo changes
# linearly inside a segment. Measure m covers beats 4*(m-1) to 4*m.
PERFORMANCE = [
    (0, 16, 72, 72),  # measures 1-4 as written
    (16, 32, 72, 92),  # 5-8 accelerando
    (32, 40, 92, 92),  # 9-10
    (40, 48, 92, 54),  # 11-12 ritardando into the fermata
    (48, 68, 66, 66),  # 13-17 "a tempo", a bit slower than the start
    (68, 76, 66, 44),  # 18-19 ritardando
    (76, 80, 44, 44),  # 20 final chord
]
FERMATAS = [(48, 3.0), (80, 2.5)]  # (beat at which the held chord ends, extra seconds)

# (step, alter, octave) per chord: right-hand arpeggio tones and left-hand bass
CHORDS = {
    "Am": {
        "rh": [("A", 0, 4), ("C", 0, 5), ("E", 0, 5), ("A", 0, 5)],
        "lh": [("A", 0, 2), ("E", 0, 3)],
    },
    "F": {
        "rh": [("F", 0, 4), ("A", 0, 4), ("C", 0, 5), ("F", 0, 5)],
        "lh": [("F", 0, 2), ("C", 0, 3)],
    },
    "C": {
        "rh": [("C", 0, 5), ("E", 0, 5), ("G", 0, 5), ("C", 0, 6)],
        "lh": [("C", 0, 3), ("G", 0, 3)],
    },
    "G": {
        "rh": [("G", 0, 4), ("B", 0, 4), ("D", 0, 5), ("G", 0, 5)],
        "lh": [("G", 0, 2), ("D", 0, 3)],
    },
}
PROGRESSION = ["Am", "F", "C", "G"] * 5  # 20 measures
FERMATA_MEASURES = {12, 20}  # a whole-note chord, held
MARKS = {5: "accel.", 11: "rit.", 13: "a tempo", 18: "rit."}
ARPEGGIO = (0, 1, 2, 3, 2, 1, 2, 1)  # eighth notes; the pattern is the same in every measure


def performed_time(beat: float) -> float:
    """Seconds at which this beat is played in the audio (the written tempo is ignored)."""
    seconds = 0.0
    for start, end, bpm0, bpm1 in PERFORMANCE:
        if beat <= start:
            break
        stop = min(beat, end)
        bpm_stop = bpm0 + (bpm1 - bpm0) * (stop - start) / (end - start)
        if bpm1 == bpm0:
            seconds += 60 * (stop - start) / bpm0
        else:  # d(seconds) = 60 / bpm(b) db with bpm linear in b
            seconds += 60 * (end - start) / (bpm1 - bpm0) * math.log(bpm_stop / bpm0)
    return seconds + sum(extra for at, extra in FERMATAS if beat >= at)


def midi(note):
    step, alter, octave = note
    return 12 * (octave + 1) + SEMITONE[step] + alter


def note_xml(note, duration, kind, staff, voice, beams=None, chord=False, fermata=False):
    step, _alter, octave = note
    beam_xml = "".join(f'<beam number="1">{b}</beam>' for b in (beams or []))
    held = '<notations><fermata type="upright"/></notations>' if fermata else ""
    return (
        f"<note>{'<chord/>' if chord else ''}<pitch><step>{step}</step><octave>{octave}</octave>"
        f"</pitch><duration>{duration}</duration><voice>{voice}</voice><type>{kind}</type>"
        f"<staff>{staff}</staff>{beam_xml}{held}</note>"
    )


def build():
    measures, events = [], []  # events: (start_beat, length_beats, midi)
    for i, name in enumerate(PROGRESSION):
        number, chord = i + 1, CHORDS[name]
        base = i * 4
        if number in FERMATA_MEASURES:
            rh = "".join(
                note_xml(n, 8, "whole", 1, 1, chord=k > 0, fermata=k == 0)
                for k, n in enumerate(chord["rh"][:3])
            )
            lh = note_xml(chord["lh"][0], 8, "whole", 2, 2, fermata=True)
            events += [(base, 4.0, midi(n)) for n in (*chord["rh"][:3], chord["lh"][0])]
        else:
            rh = ""
            for k, idx in enumerate(ARPEGGIO):
                position = ["begin", "continue", "continue", "end"][k % 4]
                rh += note_xml(chord["rh"][idx], 1, "eighth", 1, 1, [position])
                events.append((base + k / 2, 0.5, midi(chord["rh"][idx])))
            lh = ""
            for k in range(2):
                lh += note_xml(chord["lh"][k], 4, "half", 2, 2)
                events.append((base + 2 * k, 2.0, midi(chord["lh"][k])))
        attributes = ""
        if number == 1:
            attributes = (
                "<attributes><divisions>2</divisions><key><fifths>0</fifths><mode>minor</mode></key>"
                "<time><beats>4</beats><beat-type>4</beat-type></time><staves>2</staves>"
                '<clef number="1"><sign>G</sign><line>2</line></clef>'
                '<clef number="2"><sign>F</sign><line>4</line></clef></attributes>'
                '<direction placement="above"><direction-type><metronome>'
                f"<beat-unit>quarter</beat-unit><per-minute>{WRITTEN_TEMPO}</per-minute>"
                f'</metronome></direction-type><sound tempo="{WRITTEN_TEMPO}"/></direction>'
            )
        words = ""
        if number in MARKS:
            words = (
                '<direction placement="above"><direction-type>'
                f'<words font-style="italic">{MARKS[number]}</words></direction-type></direction>'
            )
        measures.append(
            f'<measure number="{number}">{attributes}{words}{rh}'
            f"<backup><duration>8</duration></backup>{lh}</measure>"
        )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<score-partwise version="3.1"><work><work-title>Rubato (test piece)</work-title></work>'
        '<identification><creator type="composer">score2video</creator></identification>'
        '<part-list><score-part id="P1"><part-name>Piano</part-name></score-part></part-list>'
        f'<part id="P1">{"".join(measures)}</part></score-partwise>'
    )
    return xml, events


def synthesise(events, path, rate=22050, lead=0.35):
    """Play the events following `performed_time`; `lead` seconds of silence come first."""
    total = max(performed_time(s + l) for s, l, _ in events) + lead + 1.5
    samples = [0.0] * int(total * rate)
    for start, length, pitch in events:
        first_t = performed_time(start) + lead
        sounding = performed_time(start + length) + lead - first_t
        freq = 440 * 2 ** ((pitch - 69) / 12)
        first = int(first_t * rate)
        count = int((sounding + 0.4) * rate)
        for n in range(count):
            t = n / rate
            envelope = (
                min(t / 0.004, 1.0)
                * math.exp(-t * 3.2)
                * (1 if t < sounding else math.exp(-(t - sounding) * 12))
            )
            value = math.sin(2 * math.pi * freq * t) + 0.3 * math.sin(4 * math.pi * freq * t)
            if first + n < len(samples):
                samples[first + n] += 0.07 * envelope * value
    peak = max(1.0, max(abs(v) for v in samples))
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(b"".join(struct.pack("<h", int(30000 * v / peak)) for v in samples))


if __name__ == "__main__":
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent)
    xml, events = build()
    (folder / "rubato.musicxml").write_text(xml, encoding="utf-8")
    synthesise(events, folder / "rubato.wav")
    print(f"wrote {folder / 'rubato.musicxml'} and {folder / 'rubato.wav'}")
