"""Sync accuracy on real piano: MAESTRO v3 audio (a piano recorded in a hall, with pedal),
scored with the beat annotations of the ASAP dataset.

    python eval/eval_maestro.py ASAP_DIR CACHE [--sample eval/maestro_sample.txt] [--out r.tsv]
    python eval/eval_maestro.py ASAP_DIR CACHE --pick 40 --seed 7 --write-sample FILE

ASAP_DIR: a clone of github.com/CPJKU/asap-dataset. CACHE: where the audio goes; only the
recordings used are read out of the 108 GB MAESTRO zip (remote, with `remotezip`).

The answer key: ASAP's performance beats, paired with the score's beats one measure at a time
(beat j of n in measure m sits at m's start + j/n of its length in Verovio's timemap). Only beats
that fall on an attack of the score count. Pieces whose measures and downbeats do not pair up
(repeats played differently from Verovio's expansion) are skipped.
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import cut_audio, run_sync, summary

MAESTRO_ZIP = (
    "https://storage.googleapis.com/magentadata/datasets/maestro/v3.0.0/maestro-v3.0.0.zip"
)
DIRECT_MIN = 0.9  # share of ASAP score beats on Verovio attacks to pair them directly
LEAD = 0.5  # ASAP's cut MIDI starts this long before the first note when the row has a start


def rows(asap: Path) -> dict[str, dict]:
    out = {}
    text = (asap / "metadata.csv").read_text(encoding="utf-8")
    for r in csv.DictReader(text.splitlines()):
        if r["maestro_audio_performance"] and (asap / r["xml_score"]).exists():
            out[r["performance_annotations"]] = r
    return out


def pick(table: dict[str, dict], n: int, seed: int) -> list[str]:
    """n performances of n different pieces."""
    rng = np.random.default_rng(seed)
    by_piece: dict[str, list[str]] = {}
    for key, r in sorted(table.items()):
        by_piece.setdefault(r["folder"], []).append(key)
    pieces = sorted(by_piece)
    chosen = rng.choice(len(pieces), size=min(n, len(pieces)), replace=False)
    return [by_piece[pieces[k]][int(rng.integers(len(by_piece[pieces[k]])))] for k in chosen]


def fetch(member: str, cache: Path) -> Path:
    dst = cache / "maestro" / Path(member).name
    if not dst.exists():
        from remotezip import RemoteZip

        dst.parent.mkdir(parents=True, exist_ok=True)
        with RemoteZip(MAESTRO_ZIP) as z:
            dst.write_bytes(z.read("maestro-v3.0.0/" + member))
    return dst


def beats(path: Path) -> list[list[float]]:
    """Performance beat times grouped by measure (a new group at each downbeat)."""
    groups: list[list[float]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        parts = line.strip().split("\t")
        if len(parts) < 3:
            continue
        t, label = float(parts[0]), parts[2].split(",")[0]
        if label == "db" or not groups:
            groups.append([])
        groups[-1].append(t)
    return groups


def evaluate(asap: Path, cache: Path, key: str, r: dict) -> dict:
    wav = fetch(r["maestro_audio_performance"].replace("{maestro}/", ""), cache)
    start = float(r["start"]) - LEAD if r["start"] else 0.0
    end = float(r["end"]) + 1.0 if r["end"] else None
    name = key.replace("/", "_").replace(".txt", ".wav")
    audio = cut_audio(wav, cache / "cut" / name, max(start, 0.0), end)

    run = run_sync(asap / r["xml_score"], audio)
    score = run.score
    starts = [e.t for e in score.events if e.measure_id]
    ends = starts[1:] + [score.duration]
    groups = beats(asap / key)
    if len(groups) == len(starts) + 1 and len(groups[-1]) == 1:
        groups = groups[:-1]  # a closing downbeat after the last measure
    out = {
        "piece": key,
        "method": run.result.method if hasattr(run.result, "method") else "",
        "matched": f"{run.result.matched}/{run.result.total}",
        "seconds": round(run.seconds, 1),
    }
    attacks = run.attacks()
    score_t, perf_t = [], []
    if len(groups) == len(starts):  # measure by measure
        out["key"] = "measures"
        for (a, b), group in zip(zip(starts, ends), groups):
            for j, t in enumerate(group):
                s = a + j * (b - a) / len(group)
                if len(attacks) and np.min(np.abs(attacks - s)) < 0.002:
                    score_t.append(s)
                    perf_t.append(t)
    else:
        # ASAP's own score beats, one per performance beat; usable when the score MIDI keeps
        # the tempo Verovio reads (then its beats fall on Verovio's attacks)
        sb = [
            float(x.split("\t")[0])
            for x in (asap / r["midi_score_annotations"]).read_text(encoding="utf-8").splitlines()
            if x.strip()
        ]
        pb = [t for g in beats(asap / key) for t in g]  # all of them, closing downbeat too
        on = [len(attacks) and np.min(np.abs(attacks - s)) < 0.002 for s in sb]
        if len(sb) != len(pb) or np.mean(on) < DIRECT_MIN:
            return out | {"skipped": f"{len(groups)} beat groups, {len(starts)} measures"}
        out["key"] = "beats"
        for s, t, ok in zip(sb, pb, on):
            if ok:
                score_t.append(s)
                perf_t.append(t)
    err = np.array([run.warp.to_audio(s) for s in score_t]) - np.array(perf_t)
    out |= summary(err)
    if len(err):
        out["first_ms"] = round(float(err[0]) * 1000)
        out["last_ms"] = round(float(err[-1]) * 1000)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("asap", type=Path)
    ap.add_argument("cache", type=Path)
    ap.add_argument("--sample", type=Path, default=Path(__file__).with_name("maestro_sample.txt"))
    ap.add_argument("--pick", type=int)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--write-sample", type=Path)
    ap.add_argument("--only", help="only pieces whose path contains this")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()

    table = rows(args.asap)
    if args.pick:
        keys = pick(table, args.pick, args.seed)
        if args.write_sample:
            args.write_sample.write_text("\n".join(keys) + "\n", encoding="utf-8")
            print(f"wrote {len(keys)} performances to {args.write_sample}")
            return
    else:
        keys = [k for k in args.sample.read_text(encoding="utf-8").split() if k]
    if args.only:
        keys = [k for k in keys if args.only in k]

    results = []
    cols = ["piece", "n", "median_ms", "p90_ms", "under100", "under200", "first_ms", "last_ms"]
    cols += ["key", "method", "matched", "seconds", "skipped"]
    for key in keys:
        try:
            res = evaluate(args.asap, args.cache, key, table[key])
        except Exception as e:  # noqa: BLE001 - one broken piece should not stop the run
            res = {"piece": key, "skipped": f"error: {e}"}
        results.append(res)
        print("\t".join(str(res.get(c, "")) for c in cols), flush=True)

    ok = [r for r in results if r.get("n")]
    if ok:
        med = [r["median_ms"] for r in ok]
        print(
            f"\n{len(ok)} pieces ({len(results) - len(ok)} skipped): median of medians "
            f"{np.median(med):.1f} ms, mean of medians {np.mean(med):.1f} ms, "
            f"pieces with median <= 25 ms: {sum(m <= 25 for m in med)}, "
            f"beats < 100 ms: {np.average([r['under100'] for r in ok], weights=[r['n'] for r in ok]):.1%}, "
            f"first attack <= 50 ms: {sum(abs(r['first_ms']) <= 50 for r in ok)}, "
            f"last attack <= 50 ms: {sum(abs(r['last_ms']) <= 50 for r in ok)}, "
            f"mean sync time {np.mean([r['seconds'] for r in ok]):.1f} s"
        )
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, cols, delimiter="\t", extrasaction="ignore")
            w.writeheader()
            w.writerows(results)


if __name__ == "__main__":
    main()
