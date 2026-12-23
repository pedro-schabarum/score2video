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
are read out of the 108 GB zip, and each is cut where ASAP says the piece ends (a MAESTRO file can
go on with the next piece). The answer key is ASAP's note alignment: it pairs the MusicXML's note
ids with the performance's notes, and Verovio keeps those ids, so every attack of the score gets
the time it was played (a chord: its notes' median). Pieces whose performance repeats what
Verovio plays once are skipped.

Per piece: median and p90 error, share of attacks under 100 / 200 ms, error of the first and last
attack (the opening and the final chord), method (`onsets` or `chroma`) and sync time.

`S2V_TWO_PASS=1` forces the two-pass chroma DTW on every piece (normally only long pieces use it),
to check it gives the same results.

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
| 2026-12-22 | `9f8ce10` | (beat key, superseded) 29 scored: median of medians 16.1 ms, 76% of beats < 100 ms | median 62.8 ms, p90 394.5 ms, < 200 ms 76% |
| 2026-12-23 | `feat/passos-claude` | note key, 32 scored (8 skipped: repeats, 1 sync failure): median of medians 17.4 ms, 18 pieces <= 25 ms, 71% of attacks < 100 ms; first attack <= 50 ms in 27, last in 23; sync 8 s a piece | median 63.1 ms, p90 394.5 ms, < 200 ms 76% |

The beat key (ASAP's beats spread evenly over each measure) misplaced the beats of a last
measure annotated only up to the final chord, and of pickups; the note key replaced it. Two
changes measured with it, each alone:

- Two-pass chroma DTW forced on every piece: identical to the full matrix on all 32 MAESTRO
  pieces and the 10 Bach10 chorales (with a band of 8 s; 4 s changed two MAESTRO pieces).
- A final chord must be heard (5% of the music's level): only Chopin op. 10 no. 10 changes, its
  last attack from +6.25 s (a faint sound in the silence after the end) to -7 ms. Tried and
  dropped: checking the chord against the number of attacks left (fixed one piece, broke three)
  and skipping candidates after a stretch of near-silence (changed nothing).

The quiet-opening fix (`9f8ce10`) against the commit before it (`34830bb`): no piece changed,
in either set; it only acts when chroma hears the music start more than 2 s before the onsets
kept (Yule's soft strings).
