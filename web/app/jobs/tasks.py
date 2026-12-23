"""Functions the RQ workers run. Each takes the id of its `job` row (the RQ job has the same
id) and reports through `state`: the row says what happened, whatever RQ does with the job.

Enqueued by path (`app.jobs.tasks.run_sync`), so the API never imports the heavy parts."""

import hashlib
import json
import logging
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import score2video
from rq import get_current_job
from rq.timeouts import JobTimeoutException
from score2video import api
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.jobs import state
from app.jobs.checks import CheckError, audio_peaks, check_art, check_audio, check_score
from app.jobs.runtime import Runtime, get_runtime
from app.models import (
    AnchorOrigin,
    AnchorSet,
    Asset,
    AssetKind,
    Job,
    Project,
    Render,
    SyncRun,
)
from app.services.editor import editor_key

log = logging.getLogger(__name__)


class JobError(Exception):
    """A failure with a message for the person (not a bug)."""


class JobCanceled(Exception):
    """The job saw its row canceled (or gone) and stopped, cleaning up after itself."""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _run(job_id: str, work) -> None:
    rt = get_runtime()
    jid = uuid.UUID(job_id)
    job = state.start(rt, jid)
    if job is None:  # canceled while queued, or the project was deleted
        return
    try:
        result = work(rt, job)
    except JobError as e:
        state.fail(rt, jid, str(e))
        return
    except JobCanceled:
        state.cancel(rt, jid)  # a no-op when the page already did it
        return
    except JobTimeoutException:  # raised inside the job by RQ's alarm
        rq_job = get_current_job()
        limit = f" ({rq_job.timeout} s)" if rq_job and rq_job.timeout else ""
        state.fail(rt, jid, f"passou do tempo limite{limit}")
        raise
    except Exception as e:
        log.exception("job %s failed", job_id)
        state.fail(rt, jid, f"erro inesperado: {type(e).__name__}: {e}")
        raise  # RQ keeps the traceback in its failed registry
    state.succeed(rt, jid, result)


def _put_json(rt: Runtime, key: str, data: dict) -> str:
    rt.storage.put_bytes(key, json.dumps(data, separators=(",", ":")).encode(), "application/json")
    return key


# --- validation ------------------------------------------------------------------------------


def validate_asset(job_id: str) -> None:
    _run(job_id, _validate)


def _validate(rt: Runtime, job: Job) -> dict:
    progress = state.Progress(rt, job.id)
    with rt.sessions() as db:
        asset = db.get(Asset, uuid.UUID(job.params["asset_id"]))
        if asset is None:
            raise JobError("o arquivo foi trocado ou apagado antes da conferência")
        kind, key, ext = asset.kind, asset.key, Path(asset.key).suffix
        asset_id = asset.id

    with TemporaryDirectory(prefix="s2v-") as tmp:
        path = Path(tmp) / f"file{ext}"
        progress("download", 0.1)
        rt.storage.download_to(key, path)
        progress("check", 0.4)
        digest = _sha256(path)
        try:
            if kind == AssetKind.score:
                meta, score = check_score(path)
                progress("editor", 0.7)
                meta["editor_key"] = _put_json(rt, editor_key(job.project_id, asset_id, "score"), {
                    "pages": score.pages, **api.score_map(score)
                })  # fmt: skip
            elif kind == AssetKind.audio:
                meta = check_audio(path, rt.settings.max_audio_minutes)
                progress("editor", 0.7)
                peaks = audio_peaks(path, meta["duration"])
                meta["peaks_key"] = _put_json(
                    rt, editor_key(job.project_id, asset_id, "peaks"), peaks
                )
            elif kind == AssetKind.art:
                meta = check_art(path, rt.settings.max_art_megapixels)
            else:
                meta = {}
            error = None
        except CheckError as e:
            meta, error = {}, str(e)

    with rt.sessions() as db:
        asset = db.get(Asset, uuid.UUID(job.params["asset_id"]))
        if asset is None:
            raise JobError("o arquivo foi trocado ou apagado durante a conferência")
        asset.meta, asset.sha256, asset.check_error = meta, digest, error
        asset.checked_at = datetime.now(UTC)
        db.commit()
    return {"asset_id": str(asset.id), "ok": error is None, "error": error, "meta": meta}


# --- sync ------------------------------------------------------------------------------------


def run_sync(job_id: str) -> None:
    _run(job_id, _sync)


def _metrics(result: api.SyncResult, data: dict, score_info: api.ScoreInfo, secs: float) -> dict:
    first = next((a for a in result.anchors if a.measure is not None), None)
    total = max(result.total, 1)
    return {
        "method": result.method,
        "matched": result.matched,
        "total": result.total,
        "heard": data["heard"],
        "heard_share": round(data["heard"] / total, 4),
        "onsets": result.onsets,
        "first_note": {"time": round(first.time, 3), "measure": first.measure} if first else None,
        "max_drift": round(result.max_drift, 3),
        "rate_spread": [round(v, 3) for v in result.rate_spread],
        "stretches": len(data["stretches"]),
        "anchors": len(result.anchors),
        "duration": round(result.duration, 3),
        "measures": score_info.measures,
        "timemap_warning": score_info.timemap_warning,
        "seconds": round(secs, 2),
    }


def _sync(rt: Runtime, job: Job) -> dict:
    began = time.monotonic()
    progress = state.Progress(rt, job.id)
    with rt.sessions() as db:
        project = db.get(Project, job.project_id)
        score = db.get(Asset, uuid.UUID(job.params["score_asset_id"]))
        audio = db.get(Asset, uuid.UUID(job.params["audio_asset_id"]))
        if project is None:
            raise JobError("o projeto foi apagado")
        if score is None or audio is None:
            raise JobError("a partitura ou o áudio foi trocado antes de a sincronia começar")
        title, score_key, audio_key = project.title, score.key, audio.key
        score_id, audio_id = score.id, audio.id

    with TemporaryDirectory(prefix="s2v-") as tmp:
        score_path = Path(tmp) / f"score{Path(score_key).suffix}"
        audio_path = Path(tmp) / f"audio{Path(audio_key).suffix}"
        progress("download", 0.01)
        rt.storage.download_to(score_key, score_path)
        rt.storage.download_to(audio_key, audio_path)
        progress("engrave", 0.04)
        try:
            engraved = api.load_score(score_path)
        except Exception as e:
            raise JobError(f"o Verovio não conseguiu ler a partitura ({e})") from e
        info = api.info(engraved)
        result = api.sync(engraved, audio_path, progress=progress.part(0.08, 0.92))
        progress("report", 0.93)
        data = api.report_data(engraved, result)
        page = api.render_report_html(data, title=title)

    run_id = uuid.uuid4()
    base = f"projects/{job.project_id}/syncs/{run_id}"
    report_key, html_key = f"{base}/report.json", f"{base}/report.html"
    rt.storage.put_bytes(report_key, json.dumps(data).encode(), "application/json")
    rt.storage.put_bytes(html_key, page.encode(), "text/html; charset=utf-8")
    metrics = _metrics(result, data, info, time.monotonic() - began)
    anchors = api.anchors_to_json(result.anchors)

    for attempt in range(5):  # two syncs of one project finishing together: numbers collide
        with rt.sessions() as db:
            if db.get(Job, job.id).status not in state.LIVE:  # canceled at the last moment
                rt.storage.delete_sync(report_key, html_key)
                return {}
            version = (
                db.scalar(
                    select(func.max(AnchorSet.version)).where(
                        AnchorSet.project_id == job.project_id
                    )
                )
                or 0
            ) + 1
            number = (
                db.scalar(
                    select(func.max(SyncRun.number)).where(SyncRun.project_id == job.project_id)
                )
                or 0
            ) + 1
            anchor_set = AnchorSet(
                project_id=job.project_id,
                version=version,
                origin=AnchorOrigin.auto,
                anchors=anchors,
                score_asset_id=score_id,
            )
            db.add(anchor_set)
            db.flush()
            run = SyncRun(
                id=run_id,
                project_id=job.project_id,
                number=number,
                job_id=job.id,
                anchor_set_id=anchor_set.id,
                score_asset_id=score_id,
                audio_asset_id=audio_id,
                method=result.method,
                metrics=metrics,
                report_key=report_key,
                report_html_key=html_key,
                core_version=score2video.__version__,
            )
            db.add(run)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                if attempt == 4:
                    raise
                continue
        break
    return {
        "sync_run_id": str(run_id),
        "number": number,
        "anchor_set_id": str(anchor_set.id),
        "anchor_version": version,
        "metrics": metrics,
    }


# --- previews and renders --------------------------------------------------------------------


def _fetch_inputs(rt: Runtime, job: Job, folder: Path) -> dict:
    """Downloads what the job renders from; the anchors as the core's objects. JobError when a
    file was replaced or removed since the job was asked for."""
    p = job.params
    with rt.sessions() as db:
        assets = {}
        for name in ("score", "audio", "art"):
            asset_id = p.get(f"{name}_asset_id")
            if asset_id is None:
                continue
            asset = db.get(Asset, uuid.UUID(asset_id))
            if asset is None:
                raise JobError(f"o arquivo ({name}) foi trocado ou apagado; peça de novo")
            assets[name] = asset.key
        anchors = None
        if p.get("anchor_set_id"):
            found = db.get(AnchorSet, uuid.UUID(p["anchor_set_id"]))
            if found is None:
                raise JobError("a versão das âncoras foi apagada")
            anchors = api.anchors_from_json(found.anchors)
    paths = {}
    for name, key in assets.items():
        paths[name] = folder / f"{name}{Path(key).suffix}"
        rt.storage.download_to(key, paths[name])
    return {"paths": paths, "anchors": anchors}


def _options(rt: Runtime, params: dict, inputs: dict, processes: int) -> api.RenderOptions:
    values = dict(params["options"])
    values["background"] = str(inputs["paths"]["art"]) if "art" in inputs["paths"] else None
    values["jobs"] = processes
    values["auto_sync"] = False
    try:
        return api.RenderOptions.from_dict(values)
    except ValueError as e:  # checked by the API; never trust that alone
        raise JobError(f"opções inválidas: {e}") from e


def run_preview(job_id: str) -> None:
    _run(job_id, _preview)


def _preview(rt: Runtime, job: Job) -> dict:
    progress = state.Progress(rt, job.id)
    with TemporaryDirectory(prefix="s2v-") as tmp:
        progress("download", 0.05)
        inputs = _fetch_inputs(rt, job, Path(tmp))
        opts = _options(rt, job.params, inputs, 1)
        progress("engrave", 0.3)
        out = Path(tmp) / "preview.png"
        try:
            api.preview(
                inputs["paths"]["score"],
                out,
                float(job.params["at"]),
                audio=inputs["paths"]["audio"],
                options=opts,
                anchors=inputs["anchors"],
            )
        except ValueError as e:
            raise JobError(str(e)) from e
        progress("upload", 0.9)
        key = f"projects/{job.project_id}/previews/{job.id}.png"
        rt.storage.upload_file(key, out, "image/png")
    rt.storage.delete_others(f"projects/{job.project_id}/previews/", keep=key)
    return {"key": key, "url": f"/api/projects/{job.project_id}/previews/{job.id}"}


CANCEL_CHECK = 1.0  # seconds between looks at the job's row while frames are made


def run_render(job_id: str) -> None:
    _run(job_id, _render)


def _render(rt: Runtime, job: Job) -> dict:
    began = time.monotonic()
    progress = state.Progress(rt, job.id)
    render_id = uuid.UUID(job.params["render_id"])
    last = [0.0, False]

    def canceled() -> bool:
        """The row says canceled, or is gone (the project was deleted)."""
        now = time.monotonic()
        if now - last[0] >= CANCEL_CHECK:
            last[0] = now
            with rt.sessions() as db:
                row = db.get(Job, job.id)
                last[1] = row is None or row.status not in state.LIVE
        return last[1]

    messages: list[str] = []
    with TemporaryDirectory(prefix="s2v-") as tmp:
        progress("download", 0.01)
        inputs = _fetch_inputs(rt, job, Path(tmp))
        opts = _options(rt, job.params, inputs, rt.settings.render_processes)
        out = Path(tmp) / "video.mp4"
        try:
            result = api.render(
                inputs["paths"]["score"],
                out,
                audio=inputs["paths"]["audio"],
                options=opts,
                anchors=inputs["anchors"],
                progress=progress.part(0.03, 0.95),
                cancel=canceled,
                log=messages.append,
            )
        except api.Cancelled as e:
            raise JobCanceled() from e
        except ValueError as e:
            raise JobError(str(e)) from e
        if canceled():
            raise JobCanceled()
        progress("upload", 0.96)
        key = f"projects/{job.project_id}/renders/{render_id}.mp4"
        rt.storage.upload_file(key, out, "video/mp4")
        size = out.stat().st_size

    with rt.sessions() as db:
        render = db.get(Render, render_id)
        row = db.get(Job, job.id)
        if render is None or row is None or row.status not in state.LIVE:
            rt.storage.delete_sync(key)  # deleted or canceled while uploading
            raise JobCanceled()
        render.video_key, render.size = key, size
        render.duration, render.frames, render.scale = result.duration, result.frames, result.scale
        render.messages = messages
        render.core_version = score2video.__version__
        render.finished_at = datetime.now(UTC)
        number = render.number
        db.commit()
    return {
        "render_id": str(render_id),
        "number": number,
        "size": size,
        "duration": round(result.duration, 3),
        "seconds": round(time.monotonic() - began, 1),
    }


# --- RQ callbacks (run by the worker when the job itself could not report) -------------------


def on_failure(rq_job, connection, exc_type, exc_value, tb) -> None:
    """A timeout or a killed work horse: the function never got to write its failure."""
    if exc_type is not None and exc_type.__name__ == "JobTimeoutException":
        message = f"passou do tempo limite ({rq_job.timeout} s)"
    else:
        message = f"o worker parou: {exc_type.__name__ if exc_type else 'erro'}: {exc_value}"
    state.fail(get_runtime(), uuid.UUID(rq_job.id), message)  # no-op if already finished


def on_stopped(rq_job, connection) -> None:
    state.cancel(get_runtime(), uuid.UUID(rq_job.id))
