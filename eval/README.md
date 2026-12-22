# Evaluation

How well `score2video sync` places the notes on real recordings, measured against human
annotations. These scripts are not part of the package and are not run by CI: they download
datasets and take minutes.

```bash
pip install -e ".[eval]"   # remotezip, music21, mido
git clone --depth 1 https://github.com/CPJKU/asap-dataset
git clone --depth 1 https://github.com/flippy-fyp/Bach10_v1.1
```

## Piano: MAESTRO + ASAP

```bash
python eval/eval_maestro.py asap-dataset cache --out maestro.tsv
```

40 performances (one per piece, chosen with `--pick 40 --seed 7` and fixed in
`maestro_sample.txt`) of MAESTRO v3: a piano recorded in a hall, with pedal. Only those recordings
are read out of the 108 GB zip. The answer key is ASAP's performance beats, paired with the score
measure by measure; only beats on an attack count. Pieces whose repeats do not pair with
Verovio's measures are skipped: the beats are paired measure by measure when the counts agree,
or directly with ASAP's score beats when those fall on Verovio's attacks (the same tempo).

Per piece: median and p90 error, share of beats under 100 / 200 ms, error of the first and last
beat (the opening and the final chord), method (`onsets` or `chroma`) and sync time.

## Winds and strings: Bach10

```bash
python eval/eval_bach10.py Bach10_v1.1 cache --out bach10.tsv
```

Ten Bach chorales played by violin, clarinet, saxophone and bassoon, every note's onset annotated.
The MIDI is converted to MusicXML with music21; MIDI notes are paired with the annotated ones by
pitch, per voice.

## Comparing two versions

Run the same script with another checkout first on the path:

```bash
git worktree add /tmp/before <commit>
PYTHONPATH=/tmp/before/src python eval/eval_maestro.py asap-dataset cache --out before.tsv
```

## Results

| Date | Commit | MAESTRO (40) | Bach10 (1957 notes) |
|---|---|---|---|
| 2026-12-22 | `9f8ce10` | 29 scored (11 skipped): median of medians 16.1 ms, 20 pieces <= 25 ms, 76% of beats < 100 ms; first beat <= 50 ms in 25, last in 17; sync 8 s a piece | median 62.8 ms, p90 394.5 ms, < 200 ms 76% |

The quiet-opening fix (`9f8ce10`) against the commit before it (`34830bb`): no piece changed,
in either set; it only acts when chroma hears the music start more than 2 s before the onsets
kept (Yule's soft strings).
