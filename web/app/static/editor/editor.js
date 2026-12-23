// Anchor editor (W3). Plain JS, no build: talks only to the JSON API.
//
// The score comes engraved by the core (same ids as the video), with its `score_map`:
// the score time of every element and which attack (measure, note) each note is. The audio
// time of anything is the core's warp redone here (piecewise-linear through the anchors,
// extending the nearest segment), so every edit shows at once, before saving.
"use strict";

(() => {
  const root = document.getElementById("editor");
  const PID = root.dataset.project;
  const API = `/api/projects/${PID}`;
  const $ = (id) => document.getElementById(id);
  const els = {
    versions: $("ed-versions"), origin: $("ed-origin"), play: $("ed-play"), time: $("ed-time"),
    rate: $("ed-rate"), follow: $("ed-follow"), undo: $("ed-undo"), redo: $("ed-redo"),
    del: $("ed-delete"), save: $("ed-save"), download: $("ed-download"), status: $("ed-status"),
    score: $("ed-score"), overview: $("ed-overview"), canvas: $("ed-canvas"),
    zoomIn: $("ed-zoom-in"), zoomOut: $("ed-zoom-out"), stretches: $("ed-stretches"),
    order: $("ed-order"),
    audio: $("ed-audio"),
  };

  const SNAP_PX = 7; // a click this close to a heard attack lands on it
  const GRAB_PX = 6; // ... and this close to an anchor grabs it
  const NUDGE = 0.01;
  const EPS = 0.001; // anchors keep at least this much apart in audio time

  // --- state --------------------------------------------------------------------------------
  let data = null; // GET /editor
  let map = null; // score map + pages
  let peaks = null; // {rate, duration, peaks}
  let duration = 0; // audio seconds
  let anchors = []; // [{key, measure, note, s, time}] sorted by s; key "m:n" or "end"
  let attackIds = new Map(); // "m:n" -> [element ids]
  let groups = []; // [{s, ids}] sorted by score time: what lights together
  let groupAudio = []; // audio time of each group, for the current anchors
  let selectedNote = null; // "m:n" clicked in the score, waiting for a time
  let selectedAnchor = null; // key
  let unheard = new Set();
  let onsets = [];
  let undoStack = [];
  let redoStack = [];
  let dirty = false;
  let savedKey = "[]"; // the anchors as saved: back there = nothing to save
  let lit = []; // elements lit as "now"
  let litGroup = -1;
  let view = { t0: 0, spp: 0.01 }; // waveform: first second shown, seconds per CSS pixel
  let drag = null; // {key, moved, before}

  // --- helpers ------------------------------------------------------------------------------
  const keyOf = (m, n) => `${m}:${n}`;
  const clock = (t) => {
    const s = Math.max(t, 0);
    const m = Math.floor(s / 60);
    return `${m}:${(s - m * 60).toFixed(1).padStart(4, "0")}`;
  };
  const label = (a) => (a.key === "end" ? "fim" : `c. ${a.measure}, ataque ${a.note}`);
  const short = (a) => (a.key === "end" ? "fim" : `${a.measure}·${a.note}`);
  const say = (text, kind = "") => {
    els.status.textContent = text;
    els.status.className = `ed-status ${kind}`;
  };

  async function getJSON(url, opts) {
    const r = await fetch(url, { credentials: "same-origin", ...opts });
    let body = null;
    try { body = await r.json(); } catch { /* empty or not JSON */ }
    if (!r.ok) {
      const d = body && body.detail;
      const err = new Error(typeof d === "string" ? d : (d && d.message) || `erro ${r.status}`);
      err.status = r.status;
      err.code = d && d.code;
      throw err;
    }
    return body;
  }

  function scoreTime(m, n) {
    if (m === null) return map.duration;
    const times = map.attacks[m - 1];
    return times ? times[n - 1] : undefined;
  }

  // The core's interpolation (`sync.interp`), on the current anchors.
  function warp(s) {
    const n = anchors.length;
    if (n === 0) return s;
    if (n === 1) return anchors[0].time + (s - anchors[0].s);
    let lo = 0, hi = n - 1; // last anchor with a.s <= s, clamped to a segment
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1;
      if (anchors[mid].s <= s) lo = mid; else hi = mid - 1;
    }
    const i = Math.min(Math.max(lo, 0), n - 2);
    const a = anchors[i], b = anchors[i + 1];
    return a.time + ((s - a.s) * (b.time - a.time)) / (b.s - a.s);
  }

  function rewarp() {
    groupAudio = groups.map((g) => warp(g.s));
    litGroup = -1;
  }

  function fromJSON(items) {
    const out = [];
    for (const it of items) {
      if (it.measure !== undefined && it.measure !== null) {
        const note = it.note || 1;
        const s = scoreTime(it.measure, note);
        if (s === undefined) continue; // the server checked; never trust that alone
        out.push({ key: keyOf(it.measure, note), measure: it.measure, note, s, time: it.time });
      } else if (it.end !== undefined) {
        out.push({ key: "end", measure: null, note: null, s: map.duration, time: it.end });
      }
    }
    return out.sort((a, b) => a.s - b.s);
  }

  const markDirty = () => { dirty = JSON.stringify(toJSON()) !== savedKey; };

  const toJSON = () =>
    anchors.map((a) =>
      a.key === "end"
        ? { end: +a.time.toFixed(3) }
        : { measure: a.measure, note: a.note, time: +a.time.toFixed(3) }
    );

  // --- edits --------------------------------------------------------------------------------
  function snapshot() {
    return anchors.map((a) => ({ ...a }));
  }

  function changed(before) {
    undoStack.push(before);
    if (undoStack.length > 200) undoStack.shift();
    redoStack = [];
    markDirty();
    afterEdit();
  }

  function afterEdit() {
    rewarp();
    markAnchored();
    updateButtons();
    drawWave();
    drawOverview();
  }

  // Where an anchor at score time `s` may go, so audio times keep going forward.
  function room(s, ignoreKey) {
    let lo = -Infinity, hi = Infinity;
    for (const a of anchors) {
      if (a.key === ignoreKey) continue;
      if (a.s < s) lo = Math.max(lo, a.time + EPS);
      else if (a.s > s) hi = Math.min(hi, a.time - EPS);
    }
    return [Math.max(lo, 0), hi];
  }

  function setAnchor(key, time) {
    let m = null, n = null, s = map.duration;
    if (key !== "end") {
      [m, n] = key.split(":").map(Number);
      s = scoreTime(m, n);
    }
    const [lo, hi] = room(s, key);
    if (time < lo || time > hi) {
      const other = anchors.find((a) => a.key !== key && (time < lo ? a.s < s : a.s > s) &&
        Math.abs(a.time - (time < lo ? lo - EPS : hi + EPS)) < 1e-6);
      say(
        `Fora de ordem: ${key === "end" ? "o fim" : `c. ${m}, ataque ${n}`} em ${clock(time)} ` +
          `ficaria ${time < lo ? "antes" : "depois"} de ${other ? label(other) : "outra âncora"}.`,
        "error"
      );
      return false;
    }
    const before = snapshot();
    const found = anchors.find((a) => a.key === key);
    if (found) found.time = time;
    else {
      anchors.push({ key, measure: m, note: n, s, time });
      anchors.sort((a, b) => a.s - b.s);
    }
    selectedAnchor = key;
    changed(before);
    return true;
  }

  function deleteAnchor(key) {
    const before = snapshot();
    anchors = anchors.filter((a) => a.key !== key);
    if (selectedAnchor === key) selectedAnchor = null;
    changed(before);
    say(`Âncora apagada. ${anchors.length} âncoras.`);
  }

  function undo() {
    if (!undoStack.length) return;
    redoStack.push(snapshot());
    anchors = undoStack.pop();
    markDirty();
    afterEdit();
  }

  function redo() {
    if (!redoStack.length) return;
    undoStack.push(snapshot());
    anchors = redoStack.pop();
    markDirty();
    afterEdit();
  }

  function nearestOnset(t, maxDist) {
    let lo = 0, hi = onsets.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (onsets[mid] < t) lo = mid + 1; else hi = mid;
    }
    let best = null;
    for (const i of [lo - 1, lo]) {
      if (i >= 0 && i < onsets.length && Math.abs(onsets[i] - t) <= maxDist) {
        if (best === null || Math.abs(onsets[i] - t) < Math.abs(best - t)) best = onsets[i];
      }
    }
    return best;
  }

  // --- score --------------------------------------------------------------------------------
  // Verovio's SVG only, never scripts or handlers, even if a file tried to smuggle some in.
  function cleanSVG(text) {
    const doc = new DOMParser().parseFromString(text, "image/svg+xml");
    const svg = doc.documentElement;
    if (svg.nodeName !== "svg") return null;
    svg.querySelectorAll("script, foreignObject, iframe, a").forEach((n) => n.remove());
    for (const n of [svg, ...svg.querySelectorAll("*")]) {
      for (const attr of [...n.attributes]) {
        const v = attr.value.trim().toLowerCase();
        if (attr.name.startsWith("on") || ((attr.name === "href" || attr.name.endsWith(":href")) &&
            !v.startsWith("#"))) n.removeAttribute(attr.name);
      }
    }
    const w = parseFloat(svg.getAttribute("width")), h = parseFloat(svg.getAttribute("height"));
    if (w && h && !svg.getAttribute("viewBox")) svg.setAttribute("viewBox", `0 0 ${w} ${h}`);
    svg.removeAttribute("width");
    svg.removeAttribute("height");
    return document.importNode(svg, true);
  }

  function drawScore() {
    els.score.textContent = "";
    map.pages.forEach((page, i) => {
      const div = document.createElement("div");
      div.className = "ed-page";
      div.dataset.page = `página ${i + 1}`;
      const svg = cleanSVG(page);
      if (svg) div.appendChild(svg);
      els.score.appendChild(div);
    });
  }

  function byId(id) {
    return document.getElementById(id);
  }

  function classIds(cls, ids) {
    els.score.querySelectorAll(`.${cls}`).forEach((n) => n.classList.remove(cls));
    for (const id of ids) byId(id)?.classList.add(cls);
  }

  function markAnchored() {
    const ids = [];
    for (const a of anchors) if (a.key !== "end") ids.push(...(attackIds.get(a.key) || []));
    classIds("s2v-anchored", ids);
    const sel = [];
    for (const k of [selectedNote, selectedAnchor]) if (k && k !== "end") sel.push(...(attackIds.get(k) || []));
    classIds("s2v-sel", sel);
  }

  function scrollScoreTo(id, smooth = true) {
    const el = byId(id);
    if (!el) return;
    const box = el.getBoundingClientRect();
    const pane = els.score.getBoundingClientRect();
    if (box.top < pane.top + 20 || box.bottom > pane.bottom - 20) {
      els.score.scrollBy({
        top: box.top - pane.top - pane.height * 0.3,
        behavior: smooth ? "smooth" : "auto",
      });
    }
  }

  function attackAt(target) {
    for (let n = target; n && n !== els.score; n = n.parentNode) {
      if (n.id && map.attack_of[n.id]) return map.attack_of[n.id];
    }
    return null;
  }

  function onScoreClick(ev) {
    const at = attackAt(ev.target);
    if (!at) return;
    const key = keyOf(at[0], at[1]);
    const existing = anchors.find((a) => a.key === key);
    selectedNote = key;
    selectedAnchor = existing ? key : null;
    const t = existing ? existing.time : warp(scoreTime(at[0], at[1]));
    showTime(t);
    markAnchored();
    updateButtons();
    drawWave();
    say(
      existing
        ? `c. ${at[0]}, ataque ${at[1]}: âncora em ${clock(t)}. Clique na onda para mudá-la, arraste, ou Delete.`
        : `c. ${at[0]}, ataque ${at[1]} (previsto em ${clock(t)}). Clique na onda para pôr a âncora (Esc cancela).`,
      "hint"
    );
  }

  function onScoreDblClick(ev) {
    const at = attackAt(ev.target);
    if (!at) return;
    seek(warp(scoreTime(at[0], at[1])) - 0.3);
    if (els.audio.paused) els.audio.play();
  }

  // --- waveform -----------------------------------------------------------------------------
  const ctx = els.canvas.getContext("2d");
  const octx = els.overview.getContext("2d");
  const css = (name) => getComputedStyle(root).getPropertyValue(name).trim();

  function fit(canvas) {
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    canvas.getContext("2d").setTransform(dpr, 0, 0, dpr, 0, 0);
    return [w, h];
  }

  const width = () => els.canvas.clientWidth;
  const xOf = (t) => (t - view.t0) / view.spp;
  const tOf = (x) => view.t0 + x * view.spp;

  function clampView() {
    const w = width();
    const maxSpp = Math.max(duration / Math.max(w, 1), 0.0005);
    view.spp = Math.min(Math.max(view.spp, 0.0005), maxSpp);
    view.t0 = Math.min(Math.max(view.t0, 0), Math.max(duration - w * view.spp, 0));
  }

  function peakAt(t0, t1) {
    const p = peaks.peaks, r = peaks.rate;
    let a = Math.max(Math.floor(t0 * r), 0), b = Math.min(Math.ceil(t1 * r), p.length);
    if (b <= a) b = Math.min(a + 1, p.length);
    let m = 0;
    for (let i = a; i < b; i++) if (p[i] > m) m = p[i];
    return m / 255;
  }

  function drawWave() {
    if (!peaks) return;
    const [w, h] = fit(els.canvas);
    const top = 18, base = h - 4, mid = top + (base - top) / 2, half = (base - top) / 2;
    ctx.clearRect(0, 0, w, h);
    const t1 = tOf(w);

    // stretches to check
    for (const s of (data.sync && data.sync.stretches) || []) {
      if (s.end < view.t0 || s.start > t1) continue;
      ctx.fillStyle = "rgba(194, 81, 63, 0.16)";
      ctx.fillRect(xOf(s.start), top, Math.max(xOf(s.end) - xOf(s.start), 2), base - top);
    }
    // waveform
    ctx.fillStyle = "#5b5468";
    for (let x = 0; x < w; x++) {
      const v = peakAt(tOf(x), tOf(x + 1)) * half;
      ctx.fillRect(x, mid - v, 1, Math.max(v * 2, 1));
    }
    // heard attacks
    ctx.fillStyle = "rgba(233, 228, 240, 0.55)";
    for (const t of onsets) {
      if (t < view.t0 || t > t1) continue;
      ctx.fillRect(Math.round(xOf(t)), base - 14, 1, 14);
    }
    // ruler: measures where the current anchors put them
    ctx.font = "11px system-ui, sans-serif";
    ctx.textBaseline = "top";
    let lastX = -1e9;
    map.attacks.forEach((times, i) => {
      if (!times.length) return;
      const x = xOf(warp(times[0]));
      if (x < -20 || x > w + 20 || x - lastX < 26) return;
      lastX = x;
      ctx.fillStyle = "rgba(214, 167, 86, 0.8)";
      ctx.fillRect(Math.round(x), 0, 1, 6);
      ctx.fillText(String(i + 1), x + 2, 2);
    });
    // where the selected note would go now (dashed)
    if (selectedNote && selectedNote !== selectedAnchor) {
      const [m, n] = selectedNote.split(":").map(Number);
      const x = xOf(warp(scoreTime(m, n)));
      ctx.strokeStyle = css("--sel");
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(x + 0.5, top);
      ctx.lineTo(x + 0.5, base);
      ctx.stroke();
      ctx.setLineDash([]);
    }
    // anchors: lines, then labels where they fit (the selected one always)
    let labelEnd = -1e9;
    const tags = [];
    for (const a of anchors) {
      const x = xOf(a.time);
      if (x < -40 || x > w + 40) continue;
      const sel = a.key === selectedAnchor;
      ctx.fillStyle = sel ? css("--sel") : css("--anchor");
      ctx.fillRect(Math.round(x) - (sel ? 1 : 0), top, sel ? 3 : 1.5, base - top);
      const text = short(a);
      const tw = ctx.measureText(text).width + 6;
      if (sel || x >= labelEnd) {
        tags.push([x, text, tw, sel]);
        if (!sel) labelEnd = x + tw + 2;
      }
    }
    for (const [x, text, tw, sel] of tags) {
      ctx.fillStyle = sel ? css("--sel") : css("--anchor");
      ctx.fillRect(Math.round(x), top, tw, 14);
      ctx.fillStyle = "#0e0c12";
      ctx.fillText(text, x + 3, top + 1);
    }
    // playhead
    const px = xOf(els.audio.currentTime || 0);
    if (px >= 0 && px <= w) {
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(Math.round(px), 0, 1, h);
    }
  }

  function drawOverview() {
    if (!peaks) return;
    const [w, h] = fit(els.overview);
    octx.clearRect(0, 0, w, h);
    const spp = duration / w;
    octx.fillStyle = "#4a4456";
    for (let x = 0; x < w; x++) {
      const v = peakAt(x * spp, (x + 1) * spp) * (h / 2 - 2);
      octx.fillRect(x, h / 2 - v, 1, Math.max(v * 2, 1));
    }
    for (const s of (data.sync && data.sync.stretches) || []) {
      octx.fillStyle = "rgba(194, 81, 63, 0.55)";
      octx.fillRect(s.start / spp, h - 4, Math.max((s.end - s.start) / spp, 2), 4);
    }
    octx.fillStyle = css("--anchor");
    for (const a of anchors) octx.fillRect(a.time / spp, 0, 1, 5);
    octx.strokeStyle = css("--now");
    octx.strokeRect(view.t0 / spp + 0.5, 0.5, Math.max((width() * view.spp) / spp, 3), h - 1);
    octx.fillStyle = "#ffffff";
    octx.fillRect((els.audio.currentTime || 0) / spp, 0, 1, h);
  }

  function showTime(t, center = true) {
    const w = width() * view.spp;
    if (center || t < view.t0 || t > view.t0 + w) view.t0 = t - w * 0.35;
    clampView();
    drawWave();
    drawOverview();
  }

  function zoom(factor, atX = width() / 2) {
    const t = tOf(atX);
    view.spp *= factor;
    clampView();
    view.t0 = t - atX * view.spp;
    clampView();
    drawWave();
    drawOverview();
  }

  function anchorNear(x) {
    let best = null, dist = GRAB_PX + 1;
    for (const a of anchors) {
      const d = Math.abs(xOf(a.time) - x);
      if (d < dist) { best = a; dist = d; }
    }
    return best;
  }

  function snapped(t, ev) {
    if (ev.altKey) return t;
    const s = nearestOnset(t, SNAP_PX * view.spp);
    return s === null ? t : s;
  }

  function localX(ev) {
    return ev.clientX - els.canvas.getBoundingClientRect().left;
  }

  function onWaveDown(ev) {
    if (!peaks || ev.button !== 0) return;
    const x = localX(ev);
    const near = anchorNear(x);
    if (near) {
      selectedAnchor = near.key;
      selectedNote = near.key === "end" ? null : near.key;
      drag = { key: near.key, before: snapshot(), moved: false };
      els.canvas.setPointerCapture(ev.pointerId);
      els.canvas.classList.add("drag");
      markAnchored();
      updateButtons();
      drawWave();
      if (near.key !== "end") scrollScoreTo((attackIds.get(near.key) || [])[0]);
      say(`${label(near)}: ${clock(near.time)}`, "hint");
      return;
    }
    const t = snapped(tOf(x), ev);
    if (selectedNote) {
      const key = selectedNote;
      if (setAnchor(key, t)) {
        selectedNote = null;
        markAnchored();
        say(`Âncora de c. ${key.replace(":", ", ataque ")} em ${clock(t)}. ${anchors.length} âncoras.`, "ok");
      }
      return;
    }
    seek(tOf(x));
  }

  function onWaveMove(ev) {
    if (!drag) {
      els.canvas.classList.toggle("drag", !!anchorNear(localX(ev)));
      return;
    }
    const a = anchors.find((k) => k.key === drag.key);
    if (!a) return;
    const [lo, hi] = room(a.s, a.key);
    a.time = Math.min(Math.max(snapped(tOf(localX(ev)), ev), lo), Math.min(hi, duration));
    drag.moved = true;
    rewarp();
    drawWave();
    drawOverview();
    els.time.textContent = clock(a.time);
  }

  function onWaveUp() {
    if (!drag) return;
    const d = drag;
    drag = null;
    els.canvas.classList.remove("drag");
    if (d.moved) {
      undoStack.push(d.before);
      redoStack = [];
      markDirty();
      afterEdit();
      const a = anchors.find((k) => k.key === d.key);
      if (a) say(`${label(a)} movida para ${clock(a.time)}.`, "ok");
    }
  }

  function onWheel(ev) {
    if (!peaks) return;
    ev.preventDefault();
    if (ev.ctrlKey || ev.metaKey) zoom(Math.exp(ev.deltaY * 0.002), localX(ev));
    else {
      view.t0 += (ev.deltaX || ev.deltaY) * view.spp;
      clampView();
      drawWave();
      drawOverview();
    }
  }

  function onOverview(ev) {
    if (!peaks || (ev.type === "pointermove" && !(ev.buttons & 1))) return;
    const r = els.overview.getBoundingClientRect();
    const t = ((ev.clientX - r.left) / r.width) * duration;
    view.t0 = t - (width() * view.spp) / 2;
    clampView();
    drawWave();
    drawOverview();
  }

  // --- playback -----------------------------------------------------------------------------
  function seek(t) {
    els.audio.currentTime = Math.min(Math.max(t, 0), duration);
    tick(true);
  }

  function groupAt(t) {
    let lo = 0, hi = groupAudio.length - 1, found = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (groupAudio[mid] <= t) { found = mid; lo = mid + 1; } else hi = mid - 1;
    }
    return found;
  }

  function tick(force = false) {
    const t = els.audio.currentTime || 0;
    els.time.textContent = clock(t);
    const g = groupAt(t + 0.005);
    if (g !== litGroup || force) {
      for (const el of lit) el.classList.remove("s2v-now");
      lit = [];
      if (g >= 0) {
        for (const id of groups[g].ids) {
          const el = byId(id);
          if (el) { el.classList.add("s2v-now"); lit.push(el); }
        }
        if (els.follow.checked && !els.audio.paused && groups[g].ids.length) {
          scrollScoreTo(groups[g].ids[0]);
        }
      }
      litGroup = g;
    }
    if (!els.audio.paused && !drag) {
      const w = width() * view.spp;
      if (els.follow.checked && (t > view.t0 + w * 0.9 || t < view.t0)) view.t0 = t - w * 0.1;
      clampView();
    }
    drawWave();
    drawOverview();
  }

  function loop() {
    if (!els.audio.paused) {
      tick();
      requestAnimationFrame(loop);
    }
  }

  function togglePlay() {
    if (els.play.disabled) return;
    if (els.audio.paused) els.audio.play().catch((e) => say(`Não deu para tocar: ${e.message}`, "error"));
    else els.audio.pause();
  }

  // --- buttons, keys ------------------------------------------------------------------------
  function updateButtons() {
    els.undo.disabled = !undoStack.length;
    els.redo.disabled = !redoStack.length;
    els.del.disabled = !selectedAnchor;
    els.save.disabled = !dirty || !anchors.length;
    const next = (data.latest_version || 0) + 1;
    els.save.textContent = dirty ? `Salvar como v${next}` : "Salvo";
    document.title = `${dirty ? "• " : ""}Editor de âncoras · ${data.project.title}`;
  }

  function selectNeighbour(step) {
    if (!anchors.length) return;
    let i = anchors.findIndex((a) => a.key === selectedAnchor);
    if (i < 0) {
      const t = els.audio.currentTime || 0;
      i = step > 0 ? anchors.findIndex((a) => a.time > t) - 1 : anchors.findIndex((a) => a.time >= t);
      if (i < -1) i = anchors.length - 1;
    }
    i = Math.min(Math.max(i + step, 0), anchors.length - 1);
    const a = anchors[i];
    selectedAnchor = a.key;
    selectedNote = a.key === "end" ? null : a.key;
    showTime(a.time);
    markAnchored();
    updateButtons();
    if (a.key !== "end") scrollScoreTo((attackIds.get(a.key) || [])[0]);
    say(`${label(a)}: ${clock(a.time)} (${i + 1} de ${anchors.length})`, "hint");
  }

  function nudge(delta) {
    const a = anchors.find((k) => k.key === selectedAnchor);
    if (!a) return;
    const [lo, hi] = room(a.s, a.key);
    const t = Math.min(Math.max(a.time + delta, lo), hi);
    if (t === a.time) return;
    const before = snapshot();
    a.time = t;
    changed(before);
    say(`${label(a)}: ${clock(t)} (${(t * 1000).toFixed(0)} ms)`, "hint");
  }

  function onKey(ev) {
    const tag = (ev.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "select" || tag === "textarea") return;
    const mod = ev.ctrlKey || ev.metaKey;
    if (mod && ev.key.toLowerCase() === "s") { ev.preventDefault(); save(); return; }
    if (mod && ev.key.toLowerCase() === "z") { ev.preventDefault(); ev.shiftKey ? redo() : undo(); return; }
    if (mod && ev.key.toLowerCase() === "y") { ev.preventDefault(); redo(); return; }
    if (mod) return;
    switch (ev.key) {
      case " ":
        ev.preventDefault();
        togglePlay();
        break;
      case "Escape":
        selectedNote = selectedAnchor = null;
        markAnchored(); updateButtons(); drawWave(); say("");
        break;
      case "Delete":
      case "Backspace":
        if (selectedAnchor) { ev.preventDefault(); deleteAnchor(selectedAnchor); }
        break;
      case "ArrowLeft":
      case "ArrowRight":
        if (selectedAnchor) {
          ev.preventDefault();
          nudge((ev.key === "ArrowLeft" ? -1 : 1) * (ev.shiftKey ? 0.001 : NUDGE));
        }
        break;
      case ",":
        selectNeighbour(-1);
        break;
      case ".":
        selectNeighbour(1);
        break;
      case "a":
      case "A":
        if (selectedNote) {
          const t = els.audio.currentTime || 0;
          if (setAnchor(selectedNote, t)) say(`Âncora em ${clock(t)} (ponto que estava tocando).`, "ok");
        } else say("Selecione uma nota da partitura antes (clique nela).", "hint");
        break;
      case "e":
      case "E":
        if (setAnchor("end", els.audio.currentTime || 0)) say(`Fim marcado em ${clock(els.audio.currentTime || 0)}.`, "ok");
        break;
      default:
    }
  }

  async function save() {
    if (!dirty || !anchors.length) return;
    els.save.disabled = true;
    say("Salvando…");
    try {
      const out = await getJSON(`${API}/anchors`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          parent_version: data.anchor_set ? data.anchor_set.version : null,
          anchors: toJSON(),
        }),
      });
      const parent = data.anchor_set ? data.anchor_set.version : null;
      data.anchor_set = { ...out, parent_version: parent };
      data.latest_version = out.version;
      savedKey = JSON.stringify(toJSON());
      dirty = false;
      undoStack = [];
      redoStack = [];
      const url = new URL(location.href);
      url.searchParams.set("v", out.version);
      url.searchParams.delete("t");
      history.replaceState(null, "", url);
      await loadVersions();
      showOrigin();
      updateButtons();
      say(`Salvo como v${out.version} (${out.anchors.length} âncoras).`, "ok");
    } catch (e) {
      say(`Não salvou: ${e.message}`, "error");
      updateButtons();
    }
  }

  // --- loading ------------------------------------------------------------------------------
  async function loadVersions() {
    const list = await getJSON(`${API}/anchors`);
    els.versions.textContent = "";
    if (!list.length) {
      const o = new Option("nenhuma ainda", "");
      els.versions.add(o);
      els.versions.disabled = true;
      return;
    }
    for (const v of list) {
      const o = new Option(`v${v.version} · ${v.origin === "auto" ? "automática" : "manual"}`, v.version);
      if (data.anchor_set && v.version === data.anchor_set.version) o.selected = true;
      els.versions.add(o);
    }
    els.versions.disabled = false;
  }

  function showOrigin() {
    const a = data.anchor_set;
    let text = "";
    if (!a) text = "Sem âncoras ainda: comece pondo as suas.";
    else if (a.origin === "auto") text = `da sincronia nº ${data.sync ? data.sync.number : "?"}`;
    else text = a.parent_version ? `editada da v${a.parent_version}` : "feita à mão";
    els.origin.textContent = text;
    if (a) {
      els.download.hidden = false;
      els.download.href = `${API}/anchors/${a.version}/download`;
    }
  }

  function drawStretches() {
    const list = [...((data.sync && data.sync.stretches) || [])];
    if (els.order.value === "weight") list.sort((a, b) => b.weight - a.weight);
    els.stretches.textContent = "";
    if (!list.length) {
      const li = document.createElement("li");
      li.className = "muted";
      li.textContent = data.sync ? "Nada a conferir." : "Sem relatório de sincronia para estas âncoras.";
      els.stretches.appendChild(li);
      return;
    }
    for (const s of list) {
      const li = document.createElement("li");
      const b = document.createElement("button");
      b.type = "button";
      const ms = s.first.measure === s.last.measure ? `c. ${s.first.measure}` : `c. ${s.first.measure}–${s.last.measure}`;
      b.textContent = `${ms} · ${clock(s.start)}–${clock(s.end)}`;
      b.addEventListener("click", () => {
        view.spp = Math.max((s.end - s.start + 4) / width(), 0.0005);
        clampView();
        showTime(Math.max(s.start - 1, 0), false);
        view.t0 = Math.max(s.start - 1, 0);
        clampView();
        seek(Math.max(s.start - 1, 0));
        const id = (attackIds.get(keyOf(s.first.measure, s.first.note)) || [])[0];
        if (id) scrollScoreTo(id);
      });
      const small = document.createElement("span");
      small.className = "muted";
      small.textContent = ` ${s.kind === "unheard" ? "não ouvidos" : "salto de tempo"}${s.detail ? ` — ${s.detail}` : ""}`;
      li.append(b, small);
      els.stretches.appendChild(li);
    }
  }

  async function prepare() {
    say("Preparando a partitura e o áudio para o editor (só da primeira vez)…");
    const jobs = await getJSON(`${API}/editor/prepare`, { method: "POST" });
    for (const job of jobs) {
      for (let i = 0; i < 300; i++) {
        const j = await getJSON(`/api/jobs/${job.id}`);
        if (["succeeded", "failed", "canceled"].includes(j.status)) {
          if (j.status !== "succeeded") throw new Error(j.error || "a preparação falhou");
          break;
        }
        await new Promise((r) => setTimeout(r, 1000));
      }
    }
  }

  async function load() {
    const params = new URLSearchParams(location.search);
    const version = root.dataset.version || params.get("v");
    const q = version ? `?version=${encodeURIComponent(version)}` : "";
    try {
      data = await getJSON(`${API}/editor${q}`);
    } catch (e) {
      if (e.code !== "prepare") throw e;
      await prepare();
      data = await getJSON(`${API}/editor${q}`);
    }
    say("Carregando a partitura e a onda…");
    [map, peaks] = await Promise.all([getJSON(data.score.url), getJSON(data.audio.peaks_url)]);
    duration = data.audio.duration || peaks.duration;

    attackIds = new Map();
    for (const [id, [m, n]] of Object.entries(map.attack_of)) {
      const k = keyOf(m, n);
      if (!attackIds.has(k)) attackIds.set(k, []);
      attackIds.get(k).push(id);
    }
    const byTime = new Map();
    const measures = new Set(map.measure_ids); // lighting a measure would paint all of it
    for (const [id, s] of Object.entries(map.elements)) {
      if (measures.has(id)) continue;
      if (!byTime.has(s)) byTime.set(s, []);
      byTime.get(s).push(id);
    }
    groups = [...byTime.entries()].sort((a, b) => a[0] - b[0]).map(([s, ids]) => ({ s, ids }));
    anchors = fromJSON(data.anchor_set ? data.anchor_set.anchors : []);
    savedKey = JSON.stringify(toJSON());
    onsets = (data.sync && data.sync.onsets) || [];
    unheard = new Set(((data.sync && data.sync.unheard) || []).map(([m, n]) => keyOf(m, n)));

    drawScore();
    const unheardIds = [];
    for (const k of unheard) unheardIds.push(...(attackIds.get(k) || []));
    classIds("s2v-unheard", unheardIds);
    rewarp();
    markAnchored();

    els.audio.src = data.audio.src;
    els.audio.playbackRate = Number(els.rate.value);
    view.spp = 12 / Math.max(width(), 1); // 12 s across
    clampView();
    await loadVersions();
    showOrigin();
    drawStretches();
    updateButtons();
    const start = Number(root.dataset.start || params.get("t"));
    if (Number.isFinite(start) && start > 0) {
      view.t0 = Math.max(start - 1, 0);
      clampView();
      seek(start);
    }
    drawWave();
    drawOverview();
    els.play.disabled = false;
    const note = data.sync ? "" : " Sem sincronia por trás: não há ataques ouvidos para o ímã.";
    say(`${anchors.length} âncoras.${note} Clique numa nota para começar.`);
  }

  // --- wiring -------------------------------------------------------------------------------
  els.score.addEventListener("click", onScoreClick);
  els.score.addEventListener("dblclick", onScoreDblClick);
  els.canvas.addEventListener("pointerdown", onWaveDown);
  els.canvas.addEventListener("pointermove", onWaveMove);
  els.canvas.addEventListener("pointerup", onWaveUp);
  els.canvas.addEventListener("pointercancel", onWaveUp);
  els.canvas.addEventListener("wheel", onWheel, { passive: false });
  els.overview.addEventListener("pointerdown", onOverview);
  els.overview.addEventListener("pointermove", onOverview);
  els.zoomIn.addEventListener("click", () => zoom(0.5));
  els.zoomOut.addEventListener("click", () => zoom(2));
  els.play.addEventListener("click", togglePlay);
  els.undo.addEventListener("click", undo);
  els.redo.addEventListener("click", redo);
  els.del.addEventListener("click", () => selectedAnchor && deleteAnchor(selectedAnchor));
  els.save.addEventListener("click", save);
  els.order.addEventListener("change", () => data && drawStretches());
  els.rate.addEventListener("change", () => { els.audio.playbackRate = Number(els.rate.value); });
  els.versions.addEventListener("change", () => {
    if (dirty && !confirm("Há mudanças não salvas. Trocar de versão mesmo assim?")) {
      els.versions.value = data.anchor_set ? data.anchor_set.version : "";
      return;
    }
    dirty = false;
    location.search = `?v=${els.versions.value}`;
  });
  els.audio.addEventListener("play", () => { els.play.textContent = "⏸"; requestAnimationFrame(loop); });
  els.audio.addEventListener("pause", () => { els.play.textContent = "▶"; tick(true); });
  // The pre-signed URL behind the redirect expires after some hours: ask for a new one.
  let retried = 0;
  els.audio.addEventListener("error", () => {
    if (!data || retried > 2) return;
    retried++;
    const t = els.audio.currentTime;
    els.audio.src = `${data.audio.src}?r=${Date.now()}`;
    els.audio.addEventListener("loadedmetadata", () => { els.audio.currentTime = t; }, { once: true });
  });
  document.addEventListener("keydown", onKey);
  window.addEventListener("resize", () => { clampView(); drawWave(); drawOverview(); });
  window.addEventListener("beforeunload", (ev) => {
    if (dirty) { ev.preventDefault(); ev.returnValue = ""; }
  });

  load().catch((e) => {
    say(`Não deu para abrir o editor: ${e.message}`, "error");
  });
})();
