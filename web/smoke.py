"""Teste de ponta a ponta da app web rodando nesta máquina, pela API, como o navegador faria.

    python smoke.py --email voce@exemplo.com partitura.musicxml audio.mp3 [arte.png]

(ou ./dev.sh smoke ..., que também guarda os logs dos containers se algo falhar).

Passos: health → login → projeto novo → upload dos arquivos (formulário pré-assinado direto no
storage) → conferência de cada arquivo → sync → dados do editor de âncoras → prévia (PNG) →
vídeo de um trecho (MP4) → download. Tudo vai para a pasta smoke-AAAAMMDD-HHMMSS/: o relatório
(relatorio.txt), a prévia, o vídeo e o relatório da sincronia. O projeto fica no app para
abrir no navegador; --delete apaga no fim.

Só biblioteca padrão do Python (3.9+): roda no Windows sem instalar nada. A senha é pedida,
ou lida de S2V_SMOKE_PASSWORD.
"""

from __future__ import annotations

import argparse
import getpass
import http.cookiejar
import json
import mimetypes
import os
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

TERMINAL = {"succeeded", "failed", "canceled"}


class Failed(Exception):
    pass


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def request(self, method, path, *, data=None, json_body=None, form=None, headers=None,
                timeout=60, raw=False):  # fmt: skip
        url = path if path.startswith("http") else self.base + path
        hdrs = dict(headers or {})
        if json_body is not None:
            data = json.dumps(json_body).encode()
            hdrs["Content-Type"] = "application/json"
        elif form is not None:
            data = urllib.parse.urlencode(form).encode()
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        try:
            with self.opener.open(req, timeout=timeout) as resp:
                body = resp.read()
                status = resp.status
        except urllib.error.HTTPError as e:
            raise Failed(
                f"{method} {path}: HTTP {e.code} {e.read().decode(errors='replace')[:500]}"
            )
        except urllib.error.URLError as e:
            raise Failed(f"{method} {path}: {e.reason}")
        if raw:
            return status, body
        return status, (json.loads(body) if body else None)

    def get(self, path, **kw):
        return self.request("GET", path, **kw)[1]

    def post(self, path, body=None, **kw):
        return self.request("POST", path, json_body=body if body is not None else {}, **kw)[1]


def multipart(fields: dict, file_path: Path) -> tuple[bytes, str]:
    """The pre-signed form: every field first, then the file (the storage wants that order)."""
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n')
    ctype = fields.get("Content-Type") or mimetypes.guess_type(file_path.name)[0]
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
        f'filename="{file_path.name}"\r\nContent-Type: {ctype or "application/octet-stream"}\r\n\r\n'
    )
    body = "".join(parts).encode() + head.encode() + file_path.read_bytes()
    body += f"\r\n--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


class Smoke:
    def __init__(self, args):
        self.args = args
        self.c = Client(args.url)
        self.out = Path(args.out or time.strftime("smoke-%Y%m%d-%H%M%S"))
        self.out.mkdir(parents=True, exist_ok=True)
        self.lines: list[str] = []
        self.project = None
        self.t0 = time.monotonic()

    def log(self, msg: str) -> None:
        line = f"[{time.monotonic() - self.t0:7.1f} s] {msg}"
        print(line, flush=True)
        self.lines.append(line)

    def step(self, name: str, fn):
        start = time.monotonic()
        self.log(f"→ {name}")
        result = fn()
        self.log(f"  ok: {name} ({time.monotonic() - start:.1f} s)")
        return result

    def wait_job(self, job: dict, what: str, limit: float) -> dict:
        end = time.monotonic() + limit
        last = None
        while True:
            job = self.c.get(f"/api/jobs/{job['id']}")
            shown = (job["status"], job["stage"], int(job["progress"] * 10) * 10)  # every 10%
            if shown != last:
                self.log(f"  {what}: {job['status']} {job['stage']} {shown[2]}%")
                last = shown
            if job["status"] in TERMINAL:
                break
            if time.monotonic() > end:
                raise Failed(f"{what}: não terminou em {limit:.0f} s (status {job['status']})")
            time.sleep(1)
        if job["status"] != "succeeded":
            raise Failed(f"{what}: {job['status']}: {job.get('error')}")
        return job

    # --- steps ---------------------------------------------------------------------------

    def health(self):
        h = self.c.get("/api/health")
        self.log(f"  core {h.get('core_version')}, web {h.get('web_version')}, {h}")
        if h.get("status") != "ok":
            raise Failed(f"health não está ok: {h}")

    def login(self):
        password = os.environ.get("S2V_SMOKE_PASSWORD") or getpass.getpass(
            f"Senha de {self.args.email}: "
        )
        try:
            self.c.request(
                "POST", "/api/auth/login", form={"username": self.args.email, "password": password}
            )
        except Failed as e:
            if "LOGIN_BAD_CREDENTIALS" in str(e):
                raise Failed(f"e-mail ou senha errados para {self.args.email}") from None
            raise
        me = self.c.get("/api/users/me")
        self.log(f"  entrou como {me['email']}")

    def create_project(self):
        title = self.args.title or f"Teste local {time.strftime('%d/%m %H:%M')}"
        self.project = self.c.post("/api/projects", {"title": title, "author": "teste"})
        self.log(f"  projeto {self.project['id']}: {self.c.base}/projects/{self.project['id']}")

    def upload(self, kind: str, path: Path):
        pid = self.project["id"]
        ticket = self.c.post(
            f"/api/projects/{pid}/uploads",
            {"kind": kind, "filename": path.name, "size": path.stat().st_size},
        )
        body, ctype = multipart(ticket["fields"], path)
        status, _ = self.c.request(
            "POST", ticket["url"], data=body, headers={"Content-Type": ctype}, timeout=600,
            raw=True,
        )  # fmt: skip
        self.log(f"  {kind}: {path.name} ({path.stat().st_size / 1e6:.1f} MB) → storage {status}")
        asset = self.c.post(f"/api/projects/{pid}/assets/{ticket['asset_id']}/done")
        return asset["id"]

    def checks(self, ids: dict):
        pid = self.project["id"]
        end = time.monotonic() + 180
        while True:
            assets = {a["id"]: a for a in self.c.get(f"/api/projects/{pid}")["assets"]}
            mine = [assets[i] for i in ids.values()]
            bad = [a for a in mine if a["check_error"]]
            if bad:
                raise Failed("; ".join(f"{a['filename']}: {a['check_error']}" for a in bad))
            if all(a["checked_at"] for a in mine):
                for a in mine:
                    self.log(f"  {a['kind']} conferido: {json.dumps(a['meta'])[:200]}")
                return
            failed = [j for j in self.c.get(f"/api/projects/{pid}/jobs") if j["status"] == "failed"]
            if failed:
                raise Failed(f"conferência falhou: {failed[0].get('error')}")
            if time.monotonic() > end:
                raise Failed(
                    "as conferências não terminaram em 180 s (o worker-fast está rodando?)"
                )
            time.sleep(1)

    def sync(self):
        pid = self.project["id"]
        job = self.c.post(f"/api/projects/{pid}/sync")
        self.wait_job(job, "sync", 600)
        run = self.c.get(f"/api/projects/{pid}/syncs")[0]
        self.log(f"  sync nº {run['number']}, método {run['method']}: {json.dumps(run['metrics'])}")
        report = self.c.get(f"/api/projects/{pid}/syncs/{run['number']}/report")
        (self.out / "sync-report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
        self.log(f"  relatório: {self.c.base}/projects/{pid}/syncs/{run['number']}")

    def editor(self):
        pid = self.project["id"]
        try:
            data = self.c.get(f"/api/projects/{pid}/editor")
        except Failed as e:  # 409 prepare: uploads checked before the editor existed
            if "409" not in str(e):
                raise
            jobs = self.c.post(f"/api/projects/{pid}/editor/prepare")
            for j in jobs:
                self.wait_job(j, "preparar editor", 180)
            data = self.c.get(f"/api/projects/{pid}/editor")
        found = data.get("anchor_set") or {}
        anchors = found.get("anchors") or []
        if isinstance(anchors, dict):
            anchors = anchors.get("anchors", [])
        self.log(
            f"  editor ok (versão {found.get('version')}, {len(anchors)} âncoras): "
            f"{self.c.base}/projects/{pid}/editor"
        )

    def render_request(self) -> dict:
        opts = {"size": [1280, 720], "fps": 30}
        if self.args.art:
            opts.update(style="cinematic", intro=2.0, outro=2.0, credits=["teste local"])
        return opts

    def preview(self):
        pid = self.project["id"]
        job = self.c.post(
            f"/api/projects/{pid}/previews",
            {"options": self.render_request(), "at": self.args.start + 2},
        )
        self.wait_job(job, "prévia", 180)
        _, png = self.c.request("GET", f"/api/projects/{pid}/previews/{job['id']}", raw=True)
        (self.out / "previa.png").write_bytes(png)
        self.log(f"  prévia: {len(png) / 1e3:.0f} kB → {self.out / 'previa.png'}")

    def render(self):
        pid = self.project["id"]
        opts = self.render_request()
        opts.update(start=self.args.start, end=self.args.start + self.args.seconds)
        made = self.c.post(f"/api/projects/{pid}/renders", {"options": opts})
        self.wait_job(made["job"], "vídeo", 3600)
        r = self.c.get(f"/api/projects/{pid}/renders/{made['number']}")
        if not r["ready"]:
            raise Failed(f"vídeo terminou mas não está no storage: {r}")
        _, mp4 = self.c.request(
            "GET", f"/api/projects/{pid}/renders/{r['number']}/download", raw=True, timeout=600
        )
        if mp4[4:8] != b"ftyp":
            raise Failed("o download não é um MP4")
        (self.out / "video.mp4").write_bytes(mp4)
        self.log(
            f"  vídeo nº {r['number']}: {r['duration']:.1f} s, {r['frames']} quadros, escala "
            f"{r['scale']}%, {len(mp4) / 1e6:.1f} MB → {self.out / 'video.mp4'}"
        )
        for m in r.get("messages") or []:
            self.log(f"  core: {m}")

    def run(self) -> bool:
        a = self.args
        files = {"score": Path(a.score), "audio": Path(a.audio)}
        if a.art:
            files["art"] = Path(a.art)
        ok = True
        try:
            for f in files.values():
                if not f.is_file():
                    raise Failed(f"arquivo não encontrado: {f}")
            self.step("API responde", self.health)
            self.step("login", self.login)
            self.step("criar projeto", self.create_project)
            ids = {k: self.step(f"upload {k}", lambda k=k, p=p: self.upload(k, p))
                   for k, p in files.items()}  # fmt: skip
            self.step("conferência dos arquivos (worker-fast)", lambda: self.checks(ids))
            self.step("sync (worker-fast)", self.sync)
            self.step("dados do editor de âncoras", self.editor)
            self.step("prévia (worker-fast)", self.preview)
            self.step("vídeo de um trecho (worker-render)", self.render)
        except Failed as e:
            ok = False
            self.log(f"FALHOU: {e}")
        except Exception:  # noqa: BLE001 - the report must be written whatever went wrong
            ok = False
            self.log("ERRO INESPERADO no script:\n" + traceback.format_exc())
        finally:
            if self.project and a.delete:
                try:
                    self.c.request("DELETE", f"/api/projects/{self.project['id']}")
                    self.log("  projeto apagado (--delete)")
                except Failed as e:
                    self.log(f"  não consegui apagar o projeto: {e}")
        self.log("TUDO OK" if ok else "PAROU NO PASSO ACIMA")
        (self.out / "relatorio.txt").write_text("\n".join(self.lines) + "\n", encoding="utf-8")
        print(f"\nrelatório em {self.out / 'relatorio.txt'}")
        return ok


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("score", help="MusicXML (ex.: o Flammen)")
    p.add_argument("audio", help="gravação (MP3, WAV...)")
    p.add_argument("art", nargs="?", help="arte do fundo: com ela, o vídeo é cinematográfico")
    p.add_argument("--email", required=True, help="o usuário criado no ./dev.sh")
    p.add_argument("--url", default="http://localhost:8000")
    p.add_argument("--start", type=float, default=0.0, help="começo do trecho do vídeo (s)")
    p.add_argument("--seconds", type=float, default=20.0, help="duração do trecho (s)")
    p.add_argument("--title")
    p.add_argument("--out", help="pasta dos resultados (padrão: smoke-DATA-HORA)")
    p.add_argument("--delete", action="store_true", help="apagar o projeto no fim")
    args = p.parse_args(argv)
    return 0 if Smoke(args).run() else 1


if __name__ == "__main__":
    sys.exit(main())
