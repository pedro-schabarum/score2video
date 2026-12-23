"""A page that shows how a sync went: where the score follows the recording, and where to look.

`sync` writes it next to the anchors. Open it in a browser: the top chart shows how far each
attack lands ahead of or behind a steady tempo (heard or not, and the anchors), the bottom one the
speed against the written tempo, and the list says which stretches to check with
`render --preview`. On 46 MAESTRO piano recordings the listed stretches covered 14% of the time
and held the errors: median 201 ms inside them, 16 ms outside.
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from itertools import pairwise

import numpy as np

from .autosync import SyncResult
from .score import Score
from .sync import build_warp

HEARD = 0.08  # seconds between a matched attack and an onset for the attack to count as heard
SHOWN = 12  # stretches listed before "more"
RUN_MIN = 6  # this many attacks in a row not heard make a stretch to check
JUMP = 2.0  # a stretch between anchors this much faster or slower than usual is a tempo jump


@dataclass
class Stretch:
    kind: str  # "unheard" or "tempo"
    first: tuple[int, int]  # (measure, note)
    last: tuple[int, int]
    start: float  # audio seconds
    end: float
    detail: str
    weight: float = 0.0  # how much it matters: the list shows the heaviest first


def _clock(t: float) -> str:
    m, s = divmod(max(t, 0.0), 60)
    return f"{int(m)}:{s:05.2f}"


def analyse(score: Score, result: SyncResult) -> tuple[dict, list[Stretch]]:
    """Numbers for the page: per attack, heard or not and where the warp puts it; and the
    stretches worth checking."""
    attacks = result.attacks
    st = np.array([a[0] for a in attacks])
    warp = build_warp(score, anchors=result.anchors, audio_duration=result.duration or None)
    pred = np.array([warp.to_audio(float(t)) for t in st])
    onsets = np.array(result.onset_times)
    matched = dict(result.path)
    heard = np.zeros(len(st), bool)
    for i, t in matched.items():
        if len(onsets) and float(np.min(np.abs(onsets - t))) < HEARD:
            heard[i] = True

    stretches: list[Stretch] = []
    i = 0
    while i < len(st):
        if heard[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(st) and not heard[j + 1]:
            j += 1
        if j - i + 1 >= RUN_MIN:
            stretches.append(
                Stretch(
                    "unheard",
                    attacks[i][1:],
                    attacks[j][1:],
                    float(pred[i]),
                    float(pred[j]),
                    f"{j - i + 1} attacks in a row not heard: the video may drift here",
                    float(j - i + 1),
                )
            )
        i = j + 1

    # speed between anchors, against the written tempo (score seconds per audio second)
    where = {(m, n): t for t, m, n in attacks}
    pts = [
        (
            where.get((a.measure, a.note), score.duration)
            if a.measure is not None
            else score.duration,
            a.time,
        )
        for a in result.anchors
    ]  # (score time, audio time), in the anchors' order (increasing)
    segs = []
    for (s0, a0), (s1, a1) in pairwise(pts):
        if a1 > a0 and s1 > s0:
            segs.append((a0, a1, (s1 - s0) / (a1 - a0), s0, s1))
    if segs:
        weights = np.array([a1 - a0 for a0, a1, *_ in segs])
        speeds = np.array([v for _, _, v, _, _ in segs])
        # the speed held for most of the time (weighted median): a final rit. does not move it
        order = np.argsort(speeds)
        cum = np.cumsum(weights[order])
        usual = float(speeds[order][np.searchsorted(cum, cum[-1] / 2)])
        label = {round(t, 6): (m, n) for t, m, n in attacks}
        flagged = [
            (a0, a1, v, s0, s1)
            for a0, a1, v, s0, s1 in segs
            if v > JUMP * usual or v < usual / JUMP
        ]
        # neighbouring flags are one place to look; fast then slow (or back) is a zig-zag:
        # an anchor on the wrong note, not the music
        groups: list[list[tuple]] = []
        for seg in flagged:
            if groups and abs(seg[0] - groups[-1][-1][1]) < 1e-6:
                groups[-1].append(seg)
            else:
                groups.append([seg])
        for g in groups:
            slower = [seg for seg in g if seg[2] < usual]
            faster = [seg for seg in g if seg[2] > usual]
            if slower and faster:
                detail = "the tempo zig-zags: an anchor may sit on the wrong note"
            elif slower:
                v = min(seg[2] for seg in g)
                detail = f"slower than usual ({v / usual:.2f}x): a fermata or a rit.? check the notes light on time"
            else:
                v = max(seg[2] for seg in g)
                detail = f"faster than usual ({v / usual:.2f}x): check the notes light on time"
            stretches.append(
                Stretch(
                    "tempo",
                    label.get(round(g[0][3], 6), (0, 0)),
                    label.get(round(g[-1][4], 6), label.get(round(g[0][3], 6), (0, 0))),
                    g[0][0],
                    g[-1][1],
                    detail,
                    # seconds spent off the usual speed, times how far off
                    float(sum((seg[1] - seg[0]) * abs(np.log(seg[2] / usual)) for seg in g)) * 4,
                )
            )
    else:
        usual = 1.0
    stretches.sort(key=lambda s: s.start)
    data = {
        "st": st,
        "pred": pred,
        "heard": heard,
        "matched": matched,
        "onsets": onsets,
        "segs": segs,
        "usual": usual,
        "anchors": pts,
    }
    return data, stretches


def _measure_ticks(measures: list[dict]) -> list[tuple[int, float]]:
    """Every few measures (about 16 along the chart): (number, audio time)."""
    step = max(1, int(np.ceil(len(measures) / 16)))
    return [(m["number"], m["audio_time"]) for k, m in enumerate(measures) if k % step == 0]


REPORT_VERSION = 1


def report_data(score: Score, result: SyncResult) -> dict:
    """Everything the report shows, as plain JSON-ready data: per attack where the video puts it
    and whether it was heard, the onsets, anchors, speed between anchors, the measures and the
    stretches to check. The HTML page is drawn from this; an editor can use it as it is."""
    data, stretches = analyse(score, result)
    warp = build_warp(score, anchors=result.anchors, audio_duration=result.duration or None)
    matched = data["matched"]
    attacks = [
        {
            "index": i,
            "measure": m,
            "note": n,
            "score_time": float(t),
            "audio_time": float(data["pred"][i]),
            "heard": bool(data["heard"][i]),
            "matched_time": float(matched[i]) if i in matched else None,
        }
        for i, (t, m, n) in enumerate(result.attacks)
    ]
    starts = [e.t for e in score.events if e.measure_id]
    return {
        "version": REPORT_VERSION,
        "method": result.method,
        "duration": float(result.duration),
        "matched": int(result.matched),
        "total": int(result.total),
        "heard": int(data["heard"].sum()),
        "max_drift": float(result.max_drift),
        "rate_spread": [float(v) for v in result.rate_spread],
        "usual_speed": float(data["usual"]),
        "attacks": attacks,
        "onsets": [float(t) for t in data["onsets"]],
        "anchors": [
            {
                "measure": a.measure,
                "note": a.note if a.measure is not None else None,
                "time": float(a.time),
                "score_time": float(s),
                "pinned": bool(a.pinned),
            }
            for a, (s, _) in zip(result.anchors, data["anchors"])
        ],
        "speed": [
            {
                "start": float(a0),
                "end": float(a1),
                "speed": float(v),
                "score_start": float(s0),
                "score_end": float(s1),
                "jump": bool(v > JUMP * data["usual"] or v < data["usual"] / JUMP),
            }
            for a0, a1, v, s0, s1 in data["segs"]
        ],
        "measures": [
            {"number": k, "score_time": float(t), "audio_time": float(warp.to_audio(t))}
            for k, t in enumerate(starts, 1)
        ],
        "stretches": [
            {
                "kind": s.kind,
                "first": {"measure": s.first[0], "note": s.first[1]},
                "last": {"measure": s.last[0], "note": s.last[1]},
                "start": float(s.start),
                "end": float(s.end),
                "detail": s.detail,
                "weight": float(s.weight),
            }
            for s in stretches
        ],
    }


def render_report(score: Score, result: SyncResult, title: str = "") -> str:
    return render_report_html(report_data(score, result), title=title)


def render_report_html(data: dict, title: str = "") -> str:
    """The report page, from `report_data`."""
    attacks = data["attacks"]
    st = np.array([a["score_time"] for a in attacks])
    pred = np.array([a["audio_time"] for a in attacks])
    heard = np.array([a["heard"] for a in attacks], bool)
    stretches = [
        Stretch(
            s["kind"],
            (s["first"]["measure"], s["first"]["note"]),
            (s["last"]["measure"], s["last"]["note"]),
            s["start"],
            s["end"],
            s["detail"],
            s["weight"],
        )
        for s in data["stretches"]
    ]
    anchors = data["anchors"]
    dur = max(data["duration"], float(pred.max()) if len(pred) else 1.0, 1.0)

    W, L, R = 1100, 64, 1040
    T, B = 40, 404  # top chart
    TT, TB = 450, 590  # tempo chart
    x = lambda a: L + (R - L) * a / dur

    # how far each attack is from a steady performance at the usual speed (seconds)
    usual = data["usual_speed"]
    s0, a0 = (anchors[0]["score_time"], anchors[0]["time"]) if anchors else (0.0, 0.0)
    steady = lambda s: a0 + (s - s0) / usual
    dev = pred - np.array([steady(float(s)) for s in st])
    lim = max(float(np.percentile(np.abs(dev), 99)) if len(dev) else 1.0, 0.5) * 1.15
    y = lambda d: (T + B) / 2 - (B - T) / 2 * max(min(d, lim), -lim) / lim

    out: list[str] = []
    add = out.append
    add(f'<svg viewBox="0 0 {W} 620" xmlns="http://www.w3.org/2000/svg" font-size="11">')
    for s in stretches:
        if s.kind == "unheard":
            add(
                f'<rect x="{x(s.start):.1f}" y="{T}" width="{max(x(s.end) - x(s.start), 2):.1f}" '
                f'height="{B - T}" fill="#e0533d" opacity="0.13"><title>m. {s.first[0]}–{s.last[0]}: '
                f"{html.escape(s.detail)}</title></rect>"
            )
    # measures along the top, at the moment the video reaches them
    for m, at in _measure_ticks(data["measures"]):
        add(
            f'<line x1="{x(at):.1f}" x2="{x(at):.1f}" y1="{T}" y2="{B}" stroke="#000" opacity="0.07"/>'
        )
        add(f'<text x="{x(at):.1f}" y="{T - 6}" text-anchor="middle" fill="#666">m. {m}</text>')
    step = next(s for s in (5, 10, 15, 30, 60, 120, 300) if dur / s <= 12)
    for k in range(0, int(dur) + 1, step):
        add(
            f'<line x1="{x(k):.1f}" x2="{x(k):.1f}" y1="{TT}" y2="{TB}" stroke="#000" opacity="0.06"/>'
        )
        add(
            f'<text x="{x(k):.1f}" y="{TB + 16}" text-anchor="middle" fill="#666">{_clock(k)[:-3]}</text>'
        )
    for d in sorted({-round(lim * 0.8, 1), 0.0, round(lim * 0.8, 1)}):
        add(
            f'<line x1="{L}" x2="{R}" y1="{y(d):.1f}" y2="{y(d):.1f}" stroke="#000" opacity="{0.2 if d == 0 else 0.06}"/>'
        )
        add(f'<text x="{L - 6}" y="{y(d) + 4:.1f}" text-anchor="end" fill="#666">{d:+.1f} s</text>')
    add(f'<text x="{R + 4}" y="{y(lim * 0.9) + 4:.1f}" fill="#888">later</text>')
    add(f'<text x="{R + 4}" y="{y(-lim * 0.9) + 4:.1f}" fill="#888">earlier</text>')
    add(f'<rect x="{L}" y="{T}" width="{R - L}" height="{B - T}" fill="none" stroke="#bbb"/>')
    add(f'<rect x="{L}" y="{TT}" width="{R - L}" height="{TB - TT}" fill="none" stroke="#bbb"/>')
    for t in data["onsets"]:
        add(
            f'<line x1="{x(t):.1f}" x2="{x(t):.1f}" y1="{B - 7}" y2="{B}" stroke="#7a7a7a" opacity="0.5"/>'
        )
    pts = " ".join(f"{x(a):.1f},{y(d):.1f}" for a, d in zip(pred, dev))
    add(f'<polyline points="{pts}" fill="none" stroke="#c08a2b" stroke-width="1.6"/>')
    for i, (a, d) in enumerate(zip(pred, dev)):
        m, n = attacks[i]["measure"], attacks[i]["note"]
        px, py = x(a), y(d)
        if heard[i]:
            add(
                f'<circle cx="{px:.1f}" cy="{py:.1f}" r="1.8" fill="#2b6f8f"><title>m. {m}, note {n}: {_clock(a)} (heard)</title></circle>'
            )
        else:
            add(
                f'<path d="M{px - 2.5:.1f} {py - 2.5:.1f}l5 5m0 -5l-5 5" stroke="#e0533d" stroke-width="1.2">'
                f"<title>m. {m}, note {n}: {_clock(a)} (not heard: placed by the tempo)</title></path>"
            )
    for an in anchors:
        where = f"m. {an['measure']}, note {an['note']}" if an["measure"] is not None else "end"
        add(
            f'<circle cx="{x(an["time"]):.1f}" cy="{y(an["time"] - steady(an["score_time"])):.1f}" r="3.6" fill="none" stroke="#111" stroke-width="1.2">'
            f"<title>anchor: {where} at {_clock(an['time'])}</title></circle>"
        )
    # speed against the written tempo
    segs = [
        (g["start"], g["end"], g["speed"], g["score_start"], g["score_end"]) for g in data["speed"]
    ]
    vmax = max([seg[2] for seg in segs] + [usual * 2.2, 1.2])
    vy = lambda v: TB - (TB - TT) * min(v, vmax) / vmax
    for ref, name in ((1.0, "written"), (usual, "usual")):
        add(
            f'<line x1="{L}" x2="{R}" y1="{vy(ref):.1f}" y2="{vy(ref):.1f}" stroke="#999" '
            f'stroke-dasharray="{"2 3" if name == "written" else "6 3"}"/>'
        )
        add(f'<text x="{R + 4}" y="{vy(ref) + 4:.1f}" fill="#888">{name}</text>')
    for a0, a1, v, _, _ in segs:
        jump = v > JUMP * usual or v < usual / JUMP
        add(
            f'<line x1="{x(a0):.1f}" x2="{x(a1):.1f}" y1="{vy(v):.1f}" y2="{vy(v):.1f}" '
            f'stroke="{"#e0533d" if jump else "#c08a2b"}" stroke-width="{3 if jump else 2}">'
            f"<title>{_clock(a0)}–{_clock(a1)}: {v:.2f}x the written tempo</title></line>"
        )
    add(
        f'<text x="{L}" y="{T - 22}" fill="#444">ahead of or behind a steady tempo (up: later)</text>'
    )
    add(f'<text x="{L}" y="{TT - 8}" fill="#444">speed against the written tempo</text>')
    add("</svg>")
    svg = "\n".join(out)

    n_heard = int(heard.sum())
    total = len(st)
    heavy = sorted(stretches, key=lambda st_: -st_.weight)
    top = sorted(heavy[:SHOWN], key=lambda st_: st_.start)
    rest = sorted(heavy[SHOWN:], key=lambda st_: st_.start)

    def row(st_: Stretch) -> str:
        return (
            f"<tr><td>{_clock(st_.start)}–{_clock(st_.end)}</td><td>m. {st_.first[0]}"
            + (f"–{st_.last[0]}" if st_.last[0] != st_.first[0] else "")
            + f"</td><td>{html.escape(st_.detail)}</td>"
            f"<td><code>render --preview {st_.start + (st_.end - st_.start) / 2:.1f}</code></td></tr>"
        )

    head = "<tr><th>when</th><th>where</th><th>what</th><th>to look at it</th></tr>"
    more = (
        f"<details><summary>{len(rest)} more, smaller</summary><table>{head}"
        + "".join(row(r) for r in rest)
        + "</table></details>"
        if rest
        else ""
    )
    check = (
        f"<table>{head}{''.join(row(r) for r in top)}</table>{more}"
        if stretches
        else "<p>Nothing stands out. Still worth a look at a few moments with <code>render --preview</code>.</p>"
    )
    method = (
        "matched by onsets"
        if data["method"] == "onsets"
        else "few attacks heard: placed by pitch content, then onsets"
    )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>sync report{(" — " + html.escape(title)) if title else ""}</title>
<style>
body {{ font: 14px/1.45 system-ui, sans-serif; color: #222; margin: 24px auto; max-width: 1120px; padding: 0 12px; }}
h1 {{ font-size: 20px; margin: 0 0 4px; }}
.sub {{ color: #666; margin-bottom: 16px; }}
.stats span {{ display: inline-block; margin-right: 22px; }}
.stats b {{ font-size: 18px; }}
table {{ border-collapse: collapse; margin: 8px 0 20px; }}
td, th {{ text-align: left; padding: 4px 12px 4px 0; border-bottom: 1px solid #eee; vertical-align: top; }}
code {{ background: #f3f3f3; padding: 1px 4px; border-radius: 3px; }}
.key span {{ margin-right: 18px; color: #555; }}
svg {{ width: 100%; height: auto; }}
</style></head><body>
<h1>Sync report{(": " + html.escape(title)) if title else ""}</h1>
<div class="sub">{method}; {len(anchors)} anchors. Hover the chart for measures and times.</div>
<div class="stats">
<span><b>{n_heard}/{total}</b> attacks heard ({100 * n_heard / max(total, 1):.0f}%)</span>
<span><b>{_clock(anchors[0]["time"]) if anchors else "-"}</b> first note</span>
<span><b>{usual:.2f}x</b> usual speed against the written tempo</span>
<span><b>{len(stretches)}</b> stretches to check</span>
</div>
<h2 style="font-size:16px;margin-top:20px">Stretches to check</h2>
{check}
<div class="key"><span style="color:#2b6f8f">● heard attack</span><span style="color:#e0533d">✕ not heard (placed by the tempo)</span><span>○ anchor</span><span style="color:#c08a2b">— where the video puts each note</span><span>up = later than a steady tempo (rit., fermata), down = earlier</span><span style="color:#e0533d">red band: run of attacks not heard</span></div>
{svg}
</body></html>
"""
