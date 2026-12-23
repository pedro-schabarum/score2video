// The video page (W4): options -> preview or render, live progress, the videos made.
// Talks to the JSON API; follows a job through its server-sent events.
"use strict";

(() => {
  const form = document.getElementById("render-form");
  if (!form) return;
  const PID = form.dataset.project;
  const API = `/api/projects/${PID}`;
  const status = document.getElementById("render-status");
  const box = document.getElementById("render-job");
  const bar = box.querySelector("progress");
  const stageEl = box.querySelector(".stage");
  const cancelBtn = document.getElementById("cancel-btn");
  const previewBtn = document.getElementById("preview-btn");
  const renderBtn = document.getElementById("render-btn");
  const preview = document.getElementById("preview");
  const player = document.getElementById("player");
  const STAGES = {
    start: "começando", download: "baixando os arquivos", engrave: "lendo a partitura",
    layout: "diagramando a partitura", sync: "sincronizando", frames: "desenhando os quadros",
    upload: "guardando", done: "pronto",
  };
  let running = null; // {id, kind, source}

  const say = (text, kind = "") => {
    status.textContent = text;
    status.className = `status ${kind}`;
  };

  // "1:10", "1:10.5", "70" -> seconds; "" -> null
  function seconds(text, name) {
    const t = (text || "").trim().replace(",", ".");
    if (!t) return null;
    const parts = t.split(":").map(Number);
    if (parts.some((p) => !Number.isFinite(p) || p < 0) || parts.length > 2) {
      throw new Error(`${name}: use 70, 70.5 ou 1:10`);
    }
    return parts.length === 2 ? parts[0] * 60 + parts[1] : parts[0];
  }

  function number(name) {
    const v = form.elements[name].value.trim();
    return v === "" ? null : Number(v);
  }

  function request(withTime) {
    const f = form.elements;
    const style = f.style.value;
    const o = { style, layout: f.layout.value, size: f.size.value.split("x").map(Number) };
    o.fps = Number(f.fps.value);
    o.crf = number("crf") ?? 20;
    const start = seconds(f.start.value, "de");
    const end = seconds(f.end.value, "até");
    if (start !== null) o.start = start;
    if (end !== null) o.end = end;
    for (const k of ["scale", "systems_per_page"]) if (number(k) !== null) o[k] = number(k);
    if (f.auto_layout.checked) o.auto_layout = true;
    if (f.accent.value.trim()) o.accent = f.accent.value.trim();
    const offset = number("offset");
    if (offset) o.offset = offset;
    for (const k of ["title", "subtitle", "author"]) o[k] = f[k].value.trim() || null;
    if (style === "cinematic") {
      o.reveal = f.reveal.value;
      o.glow = number("glow") ?? 1;
      if (number("ahead") !== null) o.ahead = number("ahead");
      o.intro = number("intro") || 0;
      o.outro = number("outro") || 0;
      const credits = f.credits.value.split("\n").map((l) => l.trim()).filter(Boolean);
      if (credits.length) o.credits = credits;
    } else {
      o.theme = f.theme.value;
    }
    const anchors = f.anchors.value;
    const body = {
      options: o,
      use_anchors: anchors !== "written",
      anchor_version: anchors === "written" ? null : Number(anchors),
      use_art: f.use_art.checked,
    };
    if (withTime) {
      const at = seconds(f.at.value, "prévia em");
      body.at = at === null ? Math.min(30, Number(form.dataset.duration) / 2 || 0) : at;
    }
    return body;
  }

  async function post(url, body) {
    const r = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await r.json().catch(() => null);
    if (!r.ok) {
      const d = data && data.detail;
      throw new Error(typeof d === "string" ? d : Array.isArray(d) ? d.map((x) => x.msg).join("; ") : `erro ${r.status}`);
    }
    return data;
  }

  function busy(on) {
    previewBtn.disabled = on;
    renderBtn.disabled = on;
    box.hidden = !on;
  }

  function follow(job, kind, done) {
    running = { id: job.id, kind };
    busy(true);
    cancelBtn.hidden = kind !== "render";
    bar.value = job.progress || 0;
    stageEl.textContent = "na fila";
    const source = new EventSource(`/api/jobs/${job.id}/events`);
    running.source = source;
    source.addEventListener("job", (ev) => {
      const s = JSON.parse(ev.data);
      bar.value = s.progress || 0;
      const pct = Math.round((s.progress || 0) * 100);
      stageEl.textContent = s.status === "queued" ? "na fila" : `${STAGES[s.stage] || s.stage} · ${pct}%`;
      if (s.terminal) {
        source.close();
        running = null;
        busy(false);
        done(s);
      }
    });
    source.onerror = () => { /* the browser reconnects; the stream starts from the row */ };
  }

  async function refreshList() {
    const r = await fetch(`/projects/${PID}/renders`, { credentials: "same-origin" });
    if (r.ok) document.getElementById("renders").outerHTML = await r.text();
  }

  function watch(src) {
    const video = player.querySelector("video");
    video.src = src;
    player.hidden = false;
    player.scrollIntoView({ behavior: "smooth", block: "nearest" });
    video.play().catch(() => {});
  }

  previewBtn.addEventListener("click", async () => {
    let body;
    try { body = request(true); } catch (e) { say(e.message, "error"); return; }
    say("");
    try {
      const job = await post(`${API}/previews`, body);
      follow(job, "preview", (s) => {
        if (s.status === "succeeded") {
          preview.hidden = false;
          preview.querySelector("img").src = s.result.url;
          say(`Prévia em ${body.at.toFixed(1)} s.`, "ok");
        } else say(`A prévia falhou: ${s.error || s.status}`, "error");
      });
    } catch (e) { say(e.message, "error"); }
  });

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    let body;
    try { body = request(false); } catch (e) { say(e.message, "error"); return; }
    say("");
    try {
      const render = await post(`${API}/renders`, body);
      await refreshList();
      say(`Vídeo nº ${render.number} na fila.`);
      follow(render.job, "render", async (s) => {
        await refreshList();
        if (s.status === "succeeded") {
          say(`Vídeo nº ${render.number} pronto.`, "ok");
          watch(`${API}/renders/${render.number}/video`);
        } else if (s.status === "canceled") say(`Vídeo nº ${render.number} cancelado.`);
        else say(`O vídeo falhou: ${s.error || s.status}`, "error");
      });
    } catch (e) { say(e.message, "error"); }
  });

  cancelBtn.addEventListener("click", async () => {
    if (!running) return;
    cancelBtn.disabled = true;
    try { await post(`/api/jobs/${running.id}/cancel`, {}); } catch (e) { say(e.message, "error"); }
    cancelBtn.disabled = false;
  });

  document.addEventListener("click", async (ev) => {
    const t = ev.target;
    if (t.classList.contains("watch")) watch(t.dataset.src);
    if (t.classList.contains("remove")) {
      if (!confirm(`Apagar o vídeo nº ${t.dataset.number}? O arquivo some do armazenamento.`)) return;
      const r = await fetch(`${API}/renders/${t.dataset.number}`, { method: "DELETE", credentials: "same-origin" });
      if (r.ok) { player.hidden = true; await refreshList(); } else say(`Não apagou (erro ${r.status}).`, "error");
    }
  });

  // Cinematic-only fields follow the style; resume following a render already running.
  const cine = form.querySelector("fieldset.cine");
  const syncStyle = () => { cine.disabled = form.elements.style.value !== "cinematic"; };
  form.elements.style.addEventListener("change", syncStyle);
  syncStyle();
  fetch(`${API}/renders`, { credentials: "same-origin" }).then((r) => r.json()).then((list) => {
    const live = list.find((r) => r.job && ["queued", "running"].includes(r.job.status));
    if (live && !running) {
      say(`Vídeo nº ${live.number} em andamento.`);
      follow(live.job, "render", async (s) => {
        await refreshList();
        say(s.status === "succeeded" ? `Vídeo nº ${live.number} pronto.` : `Vídeo nº ${live.number}: ${s.status}`,
          s.status === "succeeded" ? "ok" : "");
      });
    }
  }).catch(() => {});
})();
