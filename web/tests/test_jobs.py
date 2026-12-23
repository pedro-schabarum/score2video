"""Jobs end to end: upload → validation job; score + audio → sync job → run, report, anchors.
The audio is synthesized from the example score (a public file of the repo), so the sync has
a known answer."""

import asyncio
import io
import json
import subprocess
import uuid
import wave

import numpy as np
import pytest
import score2video
from PIL import Image
from score2video import api as core
from score2video.sync import _attack_times

from app.jobs import tasks
from app.jobs.runtime import get_runtime
from app.models import JobStatus
from tests.conftest import PASSWORD, WEB, login, run_jobs
from tests.test_uploads import _post_to_storage, _ticket

EXAMPLE = WEB.parent / "examples" / "scale.musicxml"
SR = 22050
LEAD, STRETCH = 0.5, 1.1  # the recording starts 0.5 s in and plays 10% slower


def _tones(times, length):
    """Decaying piano-like bursts at `times` (seconds), like the core's own tests."""
    y = np.zeros(int(length * SR), np.float32)
    rng = np.random.default_rng(1)
    for i, t in enumerate(times):
        k = np.arange(int(0.4 * SR)) / SR
        f = 220 * 2 ** ((i % 7) / 12)
        burst = sum(np.sin(2 * np.pi * f * h * k) / h for h in (1, 2, 3, 4)) * np.exp(-k * 14)
        burst = burst + 0.2 * rng.standard_normal(len(k)) * np.exp(-k * 60)
        a = int(t * SR)
        y[a : a + len(k)] += (burst[: len(y) - a] * 0.2).astype(np.float32)
    return y


@pytest.fixture(scope="session")
def recording(tmp_path_factory) -> bytes:
    """An MP3 of the example score, played at LEAD + STRETCH × score time."""
    score = core.load_score(EXAMPLE)
    times = LEAD + STRETCH * np.array([t for ts in _attack_times(score) for t in ts])
    y = _tones(times, times[-1] + 2)
    folder = tmp_path_factory.mktemp("audio")
    wav, mp3 = folder / "scale.wav", folder / "scale.mp3"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-b:a", "96k", str(mp3)], check=True
    )
    return mp3.read_bytes()


async def _project(c, title="Escala") -> str:
    return (await c.post("/api/projects", json={"title": title})).json()["id"]


async def _upload(c, pid, kind, filename, data: bytes) -> dict:
    ticket = (await _ticket(c, pid, kind, filename, len(data))).json()
    assert (await _post_to_storage(ticket, data, filename)).status_code < 300
    r = await c.post(f"/api/projects/{pid}/assets/{ticket['asset_id']}/done")
    assert r.status_code == 200, r.text
    return r.json()


async def _asset(c, pid, asset_id) -> dict:
    project = (await c.get(f"/api/projects/{pid}")).json()
    return next(a for a in project["assets"] if a["id"] == asset_id)


async def _ready(c, app, recording) -> str:
    """A project with a checked score and audio."""
    pid = await _project(c)
    await _upload(c, pid, "score", "scale.musicxml", EXAMPLE.read_bytes())
    await _upload(c, pid, "audio", "scale.mp3", recording)
    assert run_jobs(app) == 2
    return pid


def _events(text: str) -> list[dict]:
    return [
        json.loads(block.split("data: ", 1)[1])
        for block in text.split("\n\n")
        if block.startswith("event: job")
    ]


# --- validation ------------------------------------------------------------------------------


async def test_upload_queues_a_check_of_the_score(auth_client, app):
    c = auth_client
    pid = await _project(c)
    asset = await _upload(c, pid, "score", "scale.musicxml", EXAMPLE.read_bytes())
    assert asset["checked_at"] is None
    jobs = (await c.get(f"/api/projects/{pid}/jobs")).json()
    assert [(j["kind"], j["status"]) for j in jobs] == [("validate", "queued")]

    assert run_jobs(app) == 1
    checked = await _asset(c, pid, asset["id"])
    assert checked["checked_at"] is not None and checked["check_error"] is None
    assert checked["meta"]["measures"] == 16 and checked["meta"]["pages"] == 1
    assert len(checked["sha256"]) == 64
    job = (await c.get(f"/api/jobs/{jobs[0]['id']}")).json()
    assert job["status"] == "succeeded" and job["result"]["ok"] is True
    assert job["core_version"] == score2video.__version__


async def test_done_twice_queues_one_check(auth_client, app):
    c = auth_client
    pid = await _project(c)
    asset = await _upload(c, pid, "score", "a.musicxml", EXAMPLE.read_bytes())
    await c.post(f"/api/projects/{pid}/assets/{asset['id']}/done")
    assert len((await c.get(f"/api/projects/{pid}/jobs")).json()) == 1


async def test_score_with_entities_is_refused(auth_client, app):
    evil = (
        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>'
        b"<score-partwise>&e;</score-partwise>"
    )
    c = auth_client
    pid = await _project(c)
    asset = await _upload(c, pid, "score", "evil.musicxml", evil)
    run_jobs(app)
    checked = await _asset(c, pid, asset["id"])
    assert "entidades" in checked["check_error"]
    assert "entidades" in (await c.get(f"/projects/{pid}")).text


async def test_unreadable_score_is_refused(auth_client, app):
    c = auth_client
    pid = await _project(c)
    asset = await _upload(c, pid, "score", "a.musicxml", b"<score-partwise/>")
    run_jobs(app)
    assert "Verovio" in (await _asset(c, pid, asset["id"]))["check_error"]


async def test_audio_is_probed(auth_client, app, recording):
    c = auth_client
    pid = await _project(c)
    asset = await _upload(c, pid, "audio", "scale.mp3", recording)
    run_jobs(app)
    meta = (await _asset(c, pid, asset["id"]))["meta"]
    assert meta["codec"] == "mp3" and meta["channels"] == 1
    assert 40 < meta["duration"] < 50


async def test_audio_longer_than_the_limit_is_refused(auth_client, app, recording):
    app.state.settings.max_audio_minutes = 0.5  # the runtime shares this settings object
    c = auth_client
    pid = await _project(c)
    asset = await _upload(c, pid, "audio", "scale.mp3", recording)
    run_jobs(app)
    assert "limite é 0.5 min" in (await _asset(c, pid, asset["id"]))["check_error"]


async def test_not_audio_is_refused(auth_client, app):
    c = auth_client
    pid = await _project(c)
    asset = await _upload(c, pid, "audio", "a.mp3", b"ID3" + b"\0" * 1000)
    run_jobs(app)
    assert (await _asset(c, pid, asset["id"]))["check_error"]


async def test_art_is_measured(auth_client, app):
    buf = io.BytesIO()
    Image.new("RGB", (64, 36), "navy").save(buf, "PNG")
    c = auth_client
    pid = await _project(c)
    asset = await _upload(c, pid, "art", "capa.png", buf.getvalue())
    run_jobs(app)
    checked = await _asset(c, pid, asset["id"])
    assert checked["meta"] == {"width": 64, "height": 36, "format": "PNG"}


async def test_broken_art_is_refused(auth_client, app):
    c = auth_client
    pid = await _project(c)
    asset = await _upload(c, pid, "art", "capa.png", b"\x89PNG" + b"\0" * 100)
    run_jobs(app)
    assert (await _asset(c, pid, asset["id"]))["check_error"] == "não deu para ler a imagem"


async def test_replaced_file_fails_its_check_quietly(auth_client, app):
    """The check of a file that was replaced before it ran ends as failed, with a reason."""
    c = auth_client
    pid = await _project(c)
    await _upload(c, pid, "score", "v1.musicxml", EXAMPLE.read_bytes())
    await _upload(c, pid, "score", "v2.musicxml", EXAMPLE.read_bytes())
    run_jobs(app)
    jobs = (await c.get(f"/api/projects/{pid}/jobs")).json()
    assert sorted(j["status"] for j in jobs) == ["failed", "succeeded"]
    assert "trocado" in next(j for j in jobs if j["status"] == "failed")["error"]


# --- sync ------------------------------------------------------------------------------------


async def test_sync_end_to_end(auth_client, app, recording):
    c = auth_client
    pid = await _ready(c, app, recording)

    r = await c.post(f"/api/projects/{pid}/sync")
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["kind"] == "sync" and job["status"] == "queued"
    assert job["events"] == f"/api/jobs/{job['id']}/events"
    again = await c.post(f"/api/projects/{pid}/sync")  # one at a time
    assert again.status_code == 200 and again.json()["id"] == job["id"]

    assert run_jobs(app) == 1
    done = (await c.get(f"/api/jobs/{job['id']}")).json()
    assert done["status"] == "succeeded", done["error"]
    assert done["progress"] == 1.0 and done["result"]["number"] == 1

    runs = (await c.get(f"/api/projects/{pid}/syncs")).json()
    assert [r["number"] for r in runs] == [1]
    m = runs[0]["metrics"]
    assert m["total"] == 64 and m["heard_share"] > 0.9 and m["measures"] == 16
    assert m["first_note"]["measure"] == 1
    assert m["first_note"]["time"] == pytest.approx(LEAD, abs=0.05)

    report = (await c.get(f"/api/projects/{pid}/syncs/1/report")).json()
    assert len(report["attacks"]) == 64
    late = [a["audio_time"] - (LEAD + STRETCH * a["score_time"]) for a in report["attacks"]]
    assert max(abs(d) for d in late) < 0.05  # every note where it was played

    anchors = (await c.get(f"/api/projects/{pid}/anchors")).json()
    assert [(a["version"], a["origin"]) for a in anchors] == [(1, "auto")]
    full = (await c.get(f"/api/projects/{pid}/anchors/1")).json()
    file = await c.get(f"/api/projects/{pid}/anchors/1/download")
    assert "anchors-v1.json" in file.headers["content-disposition"]
    parsed = core.anchors_from_json(json.loads(file.text))
    assert len(parsed) == len(full["anchors"]) == m["anchors"]

    page = await c.get(f"/projects/{pid}/syncs/1")
    assert page.status_code == 200 and "Sincronia nº 1" in page.text
    html = await c.get(f"/projects/{pid}/syncs/1/report.html")
    assert html.status_code == 200 and "Sync report: Escala" in html.text
    assert "sandbox" in html.headers["content-security-policy"]

    # A second sync is number 2, with anchors version 2.
    await c.post(f"/api/projects/{pid}/sync")
    run_jobs(app)
    assert [r["number"] for r in (await c.get(f"/api/projects/{pid}/syncs")).json()] == [2, 1]
    assert (await c.get(f"/api/projects/{pid}/anchors")).json()[0]["version"] == 2


async def test_sync_needs_score_and_audio(auth_client, app):
    c = auth_client
    pid = await _project(c)
    r = await c.post(f"/api/projects/{pid}/sync")
    assert r.status_code == 409 and "partitura e o áudio" in r.json()["detail"]
    await _upload(c, pid, "score", "a.musicxml", EXAMPLE.read_bytes())
    r = await c.post(f"/api/projects/{pid}/sync")
    assert r.status_code == 409 and r.json()["detail"] == "falta enviar o áudio"


async def test_sync_refuses_a_file_that_failed_its_check(auth_client, app):
    c = auth_client
    pid = await _project(c)
    await _upload(c, pid, "score", "a.musicxml", EXAMPLE.read_bytes())
    await _upload(c, pid, "audio", "a.mp3", b"ID3" + b"\0" * 1000)
    run_jobs(app)
    r = await c.post(f"/api/projects/{pid}/sync")
    assert r.status_code == 409 and r.json()["detail"].startswith("a.mp3: ")


async def test_cancel_a_queued_sync(auth_client, app, recording):
    c = auth_client
    pid = await _ready(c, app, recording)
    job = (await c.post(f"/api/projects/{pid}/sync")).json()
    r = await c.post(f"/api/jobs/{job['id']}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "canceled"
    assert run_jobs(app) == 0  # out of the queue
    assert (await c.get(f"/api/projects/{pid}/syncs")).json() == []
    # Canceling a finished job changes nothing; a new sync can start.
    assert (await c.post(f"/api/jobs/{job['id']}/cancel")).json()["status"] == "canceled"
    assert (await c.post(f"/api/projects/{pid}/sync")).status_code == 202


async def test_a_canceled_job_stays_canceled(auth_client, app, recording):
    """The worker never writes over a cancel, even if it gets to the job anyway."""
    c = auth_client
    pid = await _ready(c, app, recording)
    job = (await c.post(f"/api/projects/{pid}/sync")).json()
    await c.post(f"/api/jobs/{job['id']}/cancel")
    tasks.run_sync(job["id"])  # as if a worker had already picked it up
    assert (await c.get(f"/api/jobs/{job['id']}")).json()["status"] == "canceled"
    assert (await c.get(f"/api/projects/{pid}/syncs")).json() == []


async def test_timeout_is_recorded_by_the_callback(auth_client, app, recording):
    c = auth_client
    pid = await _ready(c, app, recording)
    job = (await c.post(f"/api/projects/{pid}/sync")).json()

    class RQJob:
        id, timeout = job["id"], 300

    class JobTimeoutException(Exception):
        pass

    tasks.on_failure(RQJob, None, JobTimeoutException, JobTimeoutException(), None)
    got = (await c.get(f"/api/jobs/{job['id']}")).json()
    assert got["status"] == "failed" and got["error"] == "passou do tempo limite (300 s)"


async def test_timeout_inside_the_job_says_so(auth_client, app, recording, monkeypatch):
    """With a real worker RQ's alarm raises inside the job; the row says it in words."""
    c = auth_client
    pid = await _ready(c, app, recording)
    job = (await c.post(f"/api/projects/{pid}/sync")).json()

    def too_slow(*args, **kwargs):
        raise tasks.JobTimeoutException("Task exceeded maximum timeout value (300 seconds)")

    monkeypatch.setattr(tasks.api, "sync", too_slow)
    run_jobs(app)
    got = (await c.get(f"/api/jobs/{job['id']}")).json()
    assert got["status"] == "failed" and got["error"] == "passou do tempo limite (300 s)"


async def test_sync_of_a_bad_score_fails_with_a_reason(auth_client, app, recording):
    """A score the check has not seen yet (or let through) fails the sync, not the worker."""
    c = auth_client
    pid = await _project(c)
    await _upload(c, pid, "score", "a.musicxml", b"<score-partwise/>")
    await _upload(c, pid, "audio", "a.mp3", recording)
    job = (await c.post(f"/api/projects/{pid}/sync")).json()  # before the checks ran
    run_jobs(app)
    got = (await c.get(f"/api/jobs/{job['id']}")).json()
    assert got["status"] == "failed" and "Verovio" in got["error"]


# --- events ----------------------------------------------------------------------------------


async def test_events_of_a_finished_job(auth_client, app, recording):
    c = auth_client
    pid = await _ready(c, app, recording)
    job = (await c.post(f"/api/projects/{pid}/sync")).json()
    run_jobs(app)
    r = await c.get(f"/api/jobs/{job['id']}/events")
    assert r.headers["content-type"].startswith("text/event-stream")
    events = _events(r.text)
    assert len(events) == 1 and events[0]["status"] == "succeeded" and events[0]["terminal"]


async def test_events_follow_a_running_job(auth_client, app, recording):
    c = auth_client
    pid = await _ready(c, app, recording)
    job = (await c.post(f"/api/projects/{pid}/sync")).json()
    # No rereading of the row: with the loop blocked below, the keepalive would fire first and
    # jump straight to the final state (right, but it would hide the progress messages).
    app.state.settings.sse_keepalive = 60

    stream = asyncio.create_task(c.get(f"/api/jobs/{job['id']}/events"))
    await asyncio.sleep(0.3)  # subscribed by now
    # Verovio only loads its fonts on the main thread, so the job runs here, blocking the
    # loop; what it publishes waits in the subscription and the stream reads it afterwards.
    tasks.run_sync(job["id"])
    events = _events((await asyncio.wait_for(stream, timeout=10)).text)
    statuses = [e["status"] for e in events]
    assert statuses[0] == "queued" and statuses[-1] == "succeeded"
    assert "running" in statuses
    stages = {e["stage"] for e in events}
    assert {"download", "engrave", "decode"} <= stages
    progress = [e["progress"] for e in events]
    assert progress == sorted(progress) and progress[-1] == 1.0


async def test_events_notice_a_job_that_ended_silently(auth_client, app, recording):
    """No message on Redis (a worker killed hard): the keepalive rereads the row."""
    c = auth_client
    pid = await _ready(c, app, recording)
    job = (await c.post(f"/api/projects/{pid}/sync")).json()

    async def fail_silently():
        await asyncio.sleep(0.2)
        async with app.state.sessionmaker() as db:
            from app.models import Job

            row = await db.get(Job, uuid.UUID(job["id"]))
            row.status, row.error = JobStatus.failed, "morreu"
            await db.commit()

    task = asyncio.create_task(fail_silently())
    r = await asyncio.wait_for(c.get(f"/api/jobs/{job['id']}/events"), timeout=10)
    await task
    events = _events(r.text)
    assert events[-1]["status"] == "failed" and events[-1]["error"] == "morreu"


async def test_page_events_are_html(auth_client, app, recording):
    c = auth_client
    pid = await _ready(c, app, recording)
    job = (await c.post(f"/api/projects/{pid}/sync")).json()
    run_jobs(app)
    r = await c.get(f"/projects/{pid}/jobs/{job['id']}/events")
    assert "event: job\ndata: <" in r.text
    assert "event: done" in r.text
    assert f"/projects/{pid}/syncs/1" in r.text


# --- pages -----------------------------------------------------------------------------------


async def test_sync_from_the_page(auth_client, app, recording):
    c = auth_client
    pid = await _ready(c, app, recording)
    page = (await c.get(f"/projects/{pid}")).text
    assert "Sincronizar" in page and "conferido" in page

    r = await c.post(f"/projects/{pid}/sync", headers={"HX-Request": "true"})
    assert r.status_code == 200 and "sse-connect" in r.text
    plain = await c.post(f"/projects/{pid}/sync")  # without HTMX: back to the page
    assert plain.status_code == 303 and plain.headers["location"] == f"/projects/{pid}"

    run_jobs(app)
    page = (await c.get(f"/projects/{pid}")).text
    assert f"/projects/{pid}/syncs/1" in page and "sse-connect" not in page
    syncs = await c.get(f"/projects/{pid}/syncs")
    assert "nº 1" in syncs.text


async def test_page_sync_without_audio_says_why(auth_client, app):
    c = auth_client
    pid = await _project(c)
    r = await c.post(f"/projects/{pid}/sync", headers={"HX-Request": "true"})
    assert r.status_code == 200 and "falta enviar" in r.text


async def test_cancel_from_the_page(auth_client, app, recording):
    c = auth_client
    pid = await _ready(c, app, recording)
    job = (await c.post(f"/api/projects/{pid}/sync")).json()
    r = await c.post(f"/projects/{pid}/jobs/{job['id']}/cancel", headers={"HX-Request": "true"})
    assert r.status_code == 200 and "cancelad" in r.text


# --- ownership and cleanup -------------------------------------------------------------------


async def test_other_peoples_jobs_and_syncs_are_404(auth_client, app, recording, settings):
    from app.cli import create_user

    c = auth_client
    pid = await _ready(c, app, recording)
    job = (await c.post(f"/api/projects/{pid}/sync")).json()
    run_jobs(app)

    await create_user(settings.database_url, "outra@example.com", PASSWORD, False)
    await c.post("/api/auth/logout")
    assert (await login(c, "outra@example.com")).status_code == 204
    for path in (
        f"/api/jobs/{job['id']}",
        f"/api/jobs/{job['id']}/events",
        f"/api/projects/{pid}/jobs",
        f"/api/projects/{pid}/syncs",
        f"/api/projects/{pid}/syncs/1/report",
        f"/api/projects/{pid}/anchors/1",
        f"/projects/{pid}/syncs/1",
        f"/projects/{pid}/syncs/1/report.html",
        f"/projects/{pid}/jobs/{job['id']}/events",
    ):
        assert (await c.get(path)).status_code == 404, path
    assert (await c.post(f"/api/jobs/{job['id']}/cancel")).status_code == 404
    assert (await c.post(f"/api/projects/{pid}/sync")).status_code == 404


async def test_deleting_a_project_removes_its_reports(auth_client, app, recording):
    c = auth_client
    pid = await _ready(c, app, recording)
    await c.post(f"/api/projects/{pid}/sync")
    run_jobs(app)
    storage = app.state.storage
    listed = storage._client.list_objects_v2(Bucket=storage.bucket, Prefix=f"projects/{pid}/")
    assert any(o["Key"].endswith("report.json") for o in listed["Contents"])
    assert (await c.delete(f"/api/projects/{pid}")).status_code == 204
    listed = storage._client.list_objects_v2(Bucket=storage.bucket, Prefix=f"projects/{pid}/")
    assert listed.get("KeyCount", 0) == 0


async def test_deleting_a_project_with_a_queued_sync(auth_client, app, recording):
    c = auth_client
    pid = await _ready(c, app, recording)
    await c.post(f"/api/projects/{pid}/sync")
    assert (await c.delete(f"/api/projects/{pid}")).status_code == 204
    assert run_jobs(app) == 0


async def test_health_reports_redis(client):
    assert (await client.get("/api/health")).json()["redis"] is True


def test_runtime_is_shared_with_the_app(app):
    assert get_runtime().redis is app.state.redis
