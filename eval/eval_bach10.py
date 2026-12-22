"""Sync accuracy on real winds and strings: the ten Bach chorales of Bach10 (violin, clarinet,
saxophone and bassoon recorded live, every note's onset annotated by hand).

    python eval/eval_bach10.py BACH10_DIR CACHE [--out r.tsv]

BACH10_DIR: a clone of github.com/flippy-fyp/Bach10_v1.1. CACHE: MusicXML converted from each
chorale's MIDI (music21) and the audio resampled for the sync.

The answer key: per voice, the MIDI notes paired with the annotated notes by pitch (longest
common subsequence; the recording ties some notes the MIDI repeats). The MIDI time of each pair
becomes score time by a straight-line fit against Verovio's timemap.
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import cut_audio, run_sync, summary


def midi_notes(path: Path) -> list[list[tuple[float, int]]]:
    """(seconds, pitch) of every note, per track with notes, in order."""
    import mido

    mid = mido.MidiFile(path)
    tempo_map, voices = [], []
    for track in mid.tracks:
        tick, notes = 0, []
        for msg in track:
            tick += msg.time
            if msg.type == "set_tempo":
                tempo_map.append((tick, msg.tempo))
            elif msg.type == "note_on" and msg.velocity > 0:
                notes.append((tick, msg.note))
        if notes:
            voices.append(notes)
    tempo_map = sorted(tempo_map) or [(0, 500000)]

    def seconds(tick: int) -> float:
        t, last_tick, tempo = 0.0, 0, 500000
        for at, tp in tempo_map:
            if at >= tick:
                break
            t += (at - last_tick) * tempo / mid.ticks_per_beat / 1e6
            last_tick, tempo = at, tp
        return t + (tick - last_tick) * tempo / mid.ticks_per_beat / 1e6

    return [[(seconds(k), p) for k, p in v] for v in voices]


def lcs_pairs(a: list[int], b: list[int]) -> list[tuple[int, int]]:
    n, m = len(a), len(b)
    dp = np.zeros((n + 1, m + 1), int)
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            dp[i, j] = dp[i + 1, j + 1] + 1 if a[i] == b[j] else max(dp[i + 1, j], dp[i, j + 1])
    i = j = 0
    out = []
    while i < n and j < m:
        if a[i] == b[j]:
            out.append((i, j))
            i, j = i + 1, j + 1
        elif dp[i + 1, j] >= dp[i, j + 1]:
            i += 1
        else:
            j += 1
    return out


def evaluate(folder: Path, cache: Path) -> dict:
    name = folder.name
    xml = cache / "xml" / f"{name}.musicxml"
    if not xml.exists():
        from music21 import converter

        xml.parent.mkdir(parents=True, exist_ok=True)
        converter.parse(folder / f"{name}.mid").write("musicxml", fp=str(xml))
    audio = cut_audio(folder / f"{name}.wav", cache / "audio" / f"{name}.wav")
    run = run_sync(xml, audio)

    gt = np.loadtxt(folder / f"{name}.txt")  # onset ms, offset ms, pitch, voice
    voices = midi_notes(folder / f"{name}.mid")
    midi_t, audio_t = [], []
    for v, notes in enumerate(voices, start=1):
        rows = gt[gt[:, 3] == v]
        rows = rows[np.argsort(rows[:, 0], kind="stable")]
        for i, j in lcs_pairs([p for _, p in notes], [int(p) for p in rows[:, 2]]):
            midi_t.append(notes[i][0])
            audio_t.append(rows[j, 0] / 1000)
    # MIDI seconds -> Verovio score seconds: the score's own onset times, fitted on a line
    score_on = np.unique([t for t, _, _ in run.score.notes])
    midi_on = np.unique([t for v in voices for t, _ in v])
    k = min(len(score_on), len(midi_on))
    slope, icept = np.polyfit(midi_on[:k], score_on[:k], 1)
    fit_err = np.max(np.abs(midi_on[:k] * slope + icept - score_on[:k]))
    score_t = np.array(midi_t) * slope + icept
    err = np.array([run.warp.to_audio(s) for s in score_t]) - np.array(audio_t)
    return {
        "piece": name,
        **summary(err),
        "fit_ms": round(float(fit_err) * 1000, 2),
        "method": run.result.method,
        "matched": f"{run.result.matched}/{run.result.total}",
        "seconds": round(run.seconds, 1),
        "_err": err,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("bach10", type=Path)
    ap.add_argument("cache", type=Path)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    cols = ["piece", "n", "median_ms", "p90_ms", "under100", "under200", "fit_ms", "method"]
    cols += ["matched", "seconds"]
    results = []
    for folder in sorted(p for p in args.bach10.iterdir() if p.is_dir() and p.name[:2].isdigit()):
        res = evaluate(folder, args.cache)
        results.append(res)
        print("\t".join(str(res.get(c, "")) for c in cols), flush=True)
    s = summary(np.concatenate([r["_err"] for r in results]))
    print(
        f"\nall {s['n']} notes: median {s['median_ms']} ms, p90 {s['p90_ms']} ms, "
        f"< 100 ms {s['under100']:.0%}, < 200 ms {s['under200']:.0%}"
    )
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, cols, delimiter="\t", extrasaction="ignore")
            w.writeheader()
            w.writerows(results)


if __name__ == "__main__":
    main()
