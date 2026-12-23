// Upload straight to the storage: ask the API for a pre-signed form, post the
// file to the storage, then tell the API it arrived.

async function api(path, body) {
  const r = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) {
    let msg = r.status + "";
    try { msg = (await r.json()).detail || msg; } catch (_) {}
    throw new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
  }
  return r.json();
}

function postToStorage(ticket, file, onProgress) {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    for (const [k, v] of Object.entries(ticket.fields)) form.append(k, v);
    form.append("file", file);  // must be last
    const xhr = new XMLHttpRequest();
    xhr.open("POST", ticket.url);
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => (xhr.status < 300 ? resolve() : reject(new Error("storage " + xhr.status)));
    xhr.onerror = () => reject(new Error("falha de rede ao enviar ao storage"));
    xhr.send(form);
  });
}

document.querySelectorAll(".upload").forEach((box) => {
  const project = box.dataset.project;
  const kind = box.dataset.kind;
  const form = box.querySelector("form");
  const bar = box.querySelector("progress");
  const status = box.querySelector(".status");

  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const file = form.file.files[0];
    if (!file) return;
    const button = form.querySelector("button");
    button.disabled = true;
    bar.hidden = false;
    bar.value = 0;
    try {
      status.textContent = "Preparando…";
      const ticket = await api(`/api/projects/${project}/uploads`, {
        kind, filename: file.name, size: file.size,
      });
      status.textContent = "Enviando…";
      await postToStorage(ticket, file, (f) => (bar.value = f));
      status.textContent = "Conferindo…";
      await api(`/api/projects/${project}/assets/${ticket.asset_id}/done`);
      location.reload();
    } catch (e) {
      status.textContent = "Erro: " + e.message;
      button.disabled = false;
      bar.hidden = true;
    }
  });

  box.querySelectorAll("a.download").forEach((a) =>
    a.addEventListener("click", async (ev) => {
      ev.preventDefault();
      const r = await fetch(`/api/projects/${project}/assets/${a.dataset.asset}/download`);
      if (r.ok) location.href = (await r.json()).url;
    })
  );
});
