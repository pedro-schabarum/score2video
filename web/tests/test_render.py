"""Previews and renders (W4): options checked by the core, the jobs end to end, the video in
the storage, cancelling and removing."""
# ruff: noqa: F811  (the `recording` fixture is imported from test_jobs)

import subprocess
import uuid

import httpx
import pytest

from app.jobs import tasks
from app.jobs.runtime import get_runtime
from app.models import Job, JobStatus
from app.queue import RENDER
from tests.conftest import PASSWORD, login, run_jobs
from tests.test_jobs import _ready, _upload, recording  # noqa: F401  (fixture)

QUICK = {"size": [640, 360], "fps": 10, "start": 0.5, "end": 2.5}  # a short, small video


async def _synced(c, app, recording) -> str:
    pid = await _ready(c, app, recording)
    await c.post(f"/api/projects/{pid}/sync")
    assert run_jobs(app) == 1
    return pid


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"layout": "sideways"}, "layout must be one of"),
        ({"colour": "red"}, "unknown render options"),
        ({"background": "/etc/passwd"}, "definidas pelo servidor"),
        ({"jobs": 16}, "definidas pelo servidor"),
        ({"size": [7680, 4320]}, "3840"),
        ({"size": [641, 360]}, "even"),
        ({"intro": 2}, "cinematic"),
        ({"style": "cinematic", "outro": 99}, "de 0 a 30"),
        ({"crf": 2}, "crf"),
        ({"start": -1}, "positivos"),
    ],
)
async def test_bad_options_are_refused(auth_client, app, recording, options, message):
    c = auth_client
    pid = await _ready(c, app, recording)
    for path in ("previews", "renders"):
        r = await c.post(f"/api/projects/{pid}/{path}", json={"options": options, "at": 1})
        assert r.status_code == 422, r.text
        assert message in r.json()["detail"]
    assert run_jobs(app, "fast", RENDER) == 0


async def test_preview(auth_client, app, recording):
    c = auth_client
    pid = await _synced(c, app, recording)
    r = await c.post(
        f"/api/projects/{pid}/previews",
        json={"options": {"style": "cinematic", "size": [640, 360]}, "at": 3.0},
    )
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["kind"] == "preview" and run_jobs(app) == 1
    done = (await c.get(f"/api/jobs/{job['id']}")).json()
    assert done["status"] == "succeeded", done["error"]
    png = await c.get(done["result"]["url"])
    assert png.status_code == 200 and png.content[:8] == b"\x89PNG\r\n\x1a\n"
    # A newer preview replaces the older one in the storage.
    again = (await c.post(f"/api/projects/{pid}/previews", json={"at": 1.0})).json()
    run_jobs(app)
    assert (await c.get(f"/api/projects/{pid}/previews/{again['id']}")).status_code == 200
    assert (await c.get(done["result"]["url"])).status_code == 404


async def test_preview_needs_a_time(auth_client, app, recording):
    c = auth_client
    pid = await _ready(c, app, recording)
    r = await c.post(f"/api/projects/{pid}/previews", json={"options": {}})
    assert r.status_code == 422


def _probe(data: bytes, tmp_path) -> dict:
    path = tmp_path / "v.mp4"
    path.write_bytes(data)
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,width,height",
         "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    import json

    return json.loads(out.stdout)


async def test_render_end_to_end(auth_client, app, recording, tmp_path):
    c = auth_client
    pid = await _synced(c, app, recording)
    r = await c.post(f"/api/projects/{pid}/renders", json={"options": QUICK})
    assert r.status_code == 202, r.text
    render = r.json()
    assert render["number"] == 1 and render["anchor_version"] == 1 and not render["ready"]
    assert render["job"]["kind"] == "render" and render["job"]["status"] == "queued"
    assert render["options"]["title"] == "Escala"  # the project's title by default
    again = await c.post(f"/api/projects/{pid}/renders", json={"options": QUICK})
    assert again.status_code == 200 and again.json()["id"] == render["id"]  # one at a time

    assert run_jobs(app) == 0  # not on the fast queue
    assert run_jobs(app, RENDER) == 1
    done = (await c.get(f"/api/projects/{pid}/renders/1")).json()
    assert done["job"]["status"] == "succeeded", done["job"]["error"]
    assert done["ready"] and done["frames"] == 20 and done["size"] > 1000
    assert done["duration"] == pytest.approx(2.0)

    video = await c.get(f"/api/projects/{pid}/renders/1/video")
    assert video.status_code == 307
    async with httpx.AsyncClient() as storage:
        data = (await storage.get(video.headers["location"])).content
    info = _probe(data, tmp_path)
    kinds = {s["codec_type"] for s in info["streams"]}
    assert kinds == {"video", "audio"}
    assert float(info["format"]["duration"]) == pytest.approx(2.0, abs=0.15)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (640, 360)
    dl = await c.get(f"/api/projects/{pid}/renders/1/download")
    assert dl.status_code == 307 and "Escala%201.mp4" in dl.headers["location"]

    # The next one is number 2; written tempo (no anchors) is allowed.
    r = await c.post(f"/api/projects/{pid}/renders", json={"options": QUICK, "use_anchors": False})
    assert r.json()["number"] == 2 and r.json()["anchor_version"] is None
    run_jobs(app, RENDER)
    assert [x["number"] for x in (await c.get(f"/api/projects/{pid}/renders")).json()] == [2, 1]

    # Removing one removes its video.
    key = f"projects/{pid}/renders/{done['id']}.mp4"
    assert await app.state.storage.read(key) is not None
    assert (await c.delete(f"/api/projects/{pid}/renders/1")).status_code == 204
    assert await app.state.storage.read(key) is None
    assert (await c.get(f"/api/projects/{pid}/renders/1")).status_code == 404


async def test_cinematic_render_with_the_art(auth_client, app, recording):
    import io

    from PIL import Image

    c = auth_client
    pid = await _synced(c, app, recording)
    buf = io.BytesIO()
    Image.new("RGB", (320, 180), (90, 40, 30)).save(buf, "PNG")
    await _upload(c, pid, "art", "arte.png", buf.getvalue())
    run_jobs(app)
    opts = QUICK | {"style": "cinematic", "intro": 1, "outro": 1, "credits": ["Pedro"]}
    r = await c.post(f"/api/projects/{pid}/renders", json={"options": opts})
    assert r.status_code == 202, r.text
    run_jobs(app, RENDER)
    done = (await c.get(f"/api/projects/{pid}/renders/1")).json()
    assert done["job"]["status"] == "succeeded", done["job"]["error"]
    assert done["duration"] == pytest.approx(4.0)  # 1 s card + 2 s of music + 1 s card
    with get_runtime().sessions() as db:
        job = db.get(Job, uuid.UUID(done["job"]["id"]))
        assert job.params["art_asset_id"] is not None


async def test_cancel_a_running_render(auth_client, app, recording, monkeypatch):
    """The render stops between frames when its row says canceled, and leaves nothing."""
    c = auth_client
    pid = await _synced(c, app, recording)
    render = (await c.post(f"/api/projects/{pid}/renders", json={"options": QUICK})).json()
    job_id = uuid.UUID(render["job"]["id"])
    real = tasks.api.render

    def render_and_cancel(*args, cancel, **kwargs):
        def cancel_soon():
            with get_runtime().sessions() as db:  # what the API does on "Cancelar"
                db.get(Job, job_id).status = JobStatus.canceled
                db.commit()
            return cancel()

        return real(*args, cancel=cancel_soon, **kwargs)

    monkeypatch.setattr(tasks.api, "render", render_and_cancel)
    monkeypatch.setattr(tasks, "CANCEL_CHECK", 0.0)
    run_jobs(app, RENDER)
    done = (await c.get(f"/api/projects/{pid}/renders/1")).json()
    assert done["job"]["status"] == "canceled" and not done["ready"]
    storage = app.state.storage
    listed = storage._client.list_objects_v2(
        Bucket=storage.bucket, Prefix=f"projects/{pid}/renders/"
    )
    assert listed.get("KeyCount", 0) == 0


async def test_cancel_a_queued_render(auth_client, app, recording):
    c = auth_client
    pid = await _synced(c, app, recording)
    render = (await c.post(f"/api/projects/{pid}/renders", json={"options": QUICK})).json()
    r = await c.post(f"/api/jobs/{render['job']['id']}/cancel")
    assert r.json()["status"] == "canceled"
    assert run_jobs(app, RENDER) == 0


async def test_render_with_stale_anchors_is_refused(auth_client, app, recording):
    from tests.test_jobs import EXAMPLE

    c = auth_client
    pid = await _synced(c, app, recording)
    await _upload(c, pid, "score", "scale2.musicxml", EXAMPLE.read_bytes())
    run_jobs(app)
    r = await c.post(f"/api/projects/{pid}/renders", json={"options": QUICK, "anchor_version": 1})
    assert r.status_code == 409
    # The newest for the current score: none, so the written tempo.
    r = await c.post(f"/api/projects/{pid}/renders", json={"options": QUICK})
    assert r.status_code == 202 and r.json()["anchor_version"] is None


async def test_render_needs_checked_files(auth_client, app):
    c = auth_client
    pid = (await c.post("/api/projects", json={"title": "x"})).json()["id"]
    r = await c.post(f"/api/projects/{pid}/renders", json={"options": QUICK})
    assert r.status_code == 409 and "falta enviar" in r.json()["detail"]


async def test_deleting_the_project_stops_its_render(auth_client, app, recording):
    c = auth_client
    pid = await _synced(c, app, recording)
    await c.post(f"/api/projects/{pid}/renders", json={"options": QUICK})
    assert (await c.delete(f"/api/projects/{pid}")).status_code == 204
    assert run_jobs(app, RENDER) == 0  # taken out of the queue


async def test_other_peoples_renders_are_404(auth_client, app, recording, settings):
    from app.cli import create_user

    c = auth_client
    pid = await _synced(c, app, recording)
    await c.post(f"/api/projects/{pid}/renders", json={"options": QUICK})
    run_jobs(app, RENDER)
    prev = (await c.post(f"/api/projects/{pid}/previews", json={"at": 1})).json()
    run_jobs(app)
    await create_user(settings.database_url, "outra@example.com", PASSWORD, False)
    await c.post("/api/auth/logout")
    assert (await login(c, "outra@example.com")).status_code == 204
    for path in (
        f"/api/projects/{pid}/renders",
        f"/api/projects/{pid}/renders/1",
        f"/api/projects/{pid}/renders/1/video",
        f"/api/projects/{pid}/renders/1/download",
        f"/api/projects/{pid}/previews/{prev['id']}",
    ):
        assert (await c.get(path)).status_code == 404, path
    assert (await c.post(f"/api/projects/{pid}/renders", json={})).status_code == 404
    assert (await c.post(f"/api/projects/{pid}/previews", json={"at": 1})).status_code == 404
    assert (await c.delete(f"/api/projects/{pid}/renders/1")).status_code == 404


async def test_render_page(auth_client, app, recording):
    c = auth_client
    pid = await _synced(c, app, recording)
    page = await c.get(f"/projects/{pid}/render")
    assert page.status_code == 200
    assert 'data-project="' in page.text and "render.js" in page.text
    assert '<option value="1">v1 · automática (mais nova)</option>' in page.text
    assert "Nenhum vídeo ainda." in page.text
    await c.post(f"/api/projects/{pid}/renders", json={"options": QUICK})
    frag = await c.get(f"/projects/{pid}/renders")
    assert "nº 1" in frag.text and "na fila" in frag.text
    run_jobs(app, RENDER)
    frag = await c.get(f"/projects/{pid}/renders")
    assert "pronto" in frag.text and f"/api/projects/{pid}/renders/1/download" in frag.text
    project = await c.get(f"/projects/{pid}")
    assert f"/projects/{pid}/render" in project.text and "1 vídeo feito" in project.text
    assert (await c.get("/static/render.js")).status_code == 200
    await c.post("/api/auth/logout")
    assert (await c.get(f"/projects/{pid}/render")).status_code == 303


async def test_render_page_without_files_says_why(auth_client, app):
    c = auth_client
    pid = (await c.post("/api/projects", json={"title": "x"})).json()["id"]
    page = await c.get(f"/projects/{pid}/render")
    assert "Envie a partitura e o áudio primeiro." in page.text
