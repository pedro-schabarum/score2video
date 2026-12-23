"""Creating, reading and canceling jobs from the API. As with projects, a job of someone
else's project behaves like one that does not exist (404)."""

import logging
import uuid
from datetime import UTC, datetime

import redis
from fastapi import HTTPException, status
from rq import Callback, Queue
from rq.command import send_stop_job_command
from rq.exceptions import InvalidJobOperation, NoSuchJobError
from rq.job import Job as RQJob
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.config import Settings
from app.jobs.state import LIVE, snapshot
from app.models import (
    AnchorSet,
    Asset,
    AssetKind,
    Job,
    JobKind,
    JobStatus,
    Project,
    SyncRun,
    User,
)
from app.queue import FAST, RENDER, publish
from app.services import projects as projects_svc

log = logging.getLogger(__name__)

TASKS = {
    JobKind.validate: "app.jobs.tasks.validate_asset",
    JobKind.sync: "app.jobs.tasks.run_sync",
    JobKind.preview: "app.jobs.tasks.run_preview",
    JobKind.render: "app.jobs.tasks.run_render",
}
# A render stops itself between frames when its row says canceled (it removes the unfinished
# video and stops ffmpeg); killing its process would leave both behind.
COOPERATIVE = frozenset({JobKind.render})


def _timeout(settings: Settings, kind: JobKind) -> int:
    return {
        JobKind.validate: settings.validate_timeout,
        JobKind.sync: settings.sync_timeout,
        JobKind.preview: settings.preview_timeout,
        JobKind.render: settings.render_timeout,
    }[kind]


def queue_of(kind: JobKind) -> str:
    return RENDER if kind == JobKind.render else FAST


def _enqueue(conn: redis.Redis, settings: Settings, job: Job) -> None:
    Queue(queue_of(job.kind), connection=conn).enqueue_call(
        TASKS[job.kind],
        args=(str(job.id),),
        timeout=_timeout(settings, job.kind),
        job_id=str(job.id),
        result_ttl=settings.job_result_ttl,
        failure_ttl=settings.job_result_ttl,
        on_failure=Callback("app.jobs.tasks.on_failure"),
        on_stopped=Callback("app.jobs.tasks.on_stopped"),
    )


async def create(
    db: AsyncSession,
    conn: redis.Redis,
    settings: Settings,
    project: Project,
    kind: JobKind,
    params: dict,
) -> Job:
    job = Job(project_id=project.id, kind=kind, params=params)
    db.add(job)
    await db.commit()
    try:
        await run_in_threadpool(_enqueue, conn, settings, job)
    except redis.RedisError as e:
        log.warning("could not enqueue job %s: %s", job.id, e)
        job.status, job.error = JobStatus.failed, "a fila de jobs (Redis) não respondeu"
        job.finished_at = datetime.now(UTC)
        await db.commit()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, job.error) from e
    return job


async def validate(db, conn, settings, project: Project, asset: Asset) -> Job:
    return await create(db, conn, settings, project, JobKind.validate, {"asset_id": str(asset.id)})


async def live_job(db: AsyncSession, project_id: uuid.UUID, kind: JobKind) -> Job | None:
    q = (
        select(Job)
        .where(Job.project_id == project_id, Job.kind == kind, Job.status.in_(LIVE))
        .order_by(Job.created_at.desc())
    )
    return await db.scalar(q)


async def start_sync(
    db: AsyncSession, conn: redis.Redis, settings: Settings, user: User, project_id: uuid.UUID
) -> tuple[Job, bool]:
    """(job, created). A project has one sync at a time: asking again returns the live one."""
    project = await projects_svc.get_project(db, user, project_id)
    current = projects_svc.current_assets(project)
    missing = [
        label
        for kind, label in ((AssetKind.score, "a partitura"), (AssetKind.audio, "o áudio"))
        if kind not in current
    ]
    if missing:
        raise HTTPException(status.HTTP_409_CONFLICT, f"falta enviar {' e '.join(missing)}")
    for kind in (AssetKind.score, AssetKind.audio):
        if current[kind].check_error:
            raise HTTPException(
                status.HTTP_409_CONFLICT, f"{current[kind].filename}: {current[kind].check_error}"
            )
    running = await live_job(db, project.id, JobKind.sync)
    if running is not None:
        return running, False
    params = {
        "score_asset_id": str(current[AssetKind.score].id),
        "audio_asset_id": str(current[AssetKind.audio].id),
    }
    return await create(db, conn, settings, project, JobKind.sync, params), True


async def get_job(db: AsyncSession, user: User, job_id: uuid.UUID) -> Job:
    q = (
        select(Job)
        .join(Project, Project.id == Job.project_id)
        .where(Job.id == job_id, Project.owner_id == user.id)
    )
    job = await db.scalar(q)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found")
    return job


async def list_jobs(
    db: AsyncSession, user: User, project_id: uuid.UUID, limit: int = 20
) -> list[Job]:
    await projects_svc.get_project(db, user, project_id)
    q = select(Job).where(Job.project_id == project_id).order_by(Job.created_at.desc()).limit(limit)
    return list((await db.scalars(q)).all())


def _stop(conn: redis.Redis, job_id: str, kill: bool = True) -> None:
    """Takes the job out of the queue, or kills the process running it (unless `kill` is
    false: a cooperative job sees its row and stops by itself)."""
    try:
        rq_job = RQJob.fetch(job_id, connection=conn)
    except NoSuchJobError:
        return
    if rq_job.get_status() in ("queued", "deferred", "scheduled"):
        rq_job.cancel()
        return
    if not kill:
        return
    try:
        send_stop_job_command(conn, job_id)
    except InvalidJobOperation:  # finished between the two calls
        pass


async def cancel(db: AsyncSession, conn: redis.Redis, user: User, job_id: uuid.UUID) -> Job:
    job = await get_job(db, user, job_id)
    if job.status not in LIVE:
        return job
    job.status, job.finished_at = JobStatus.canceled, datetime.now(UTC)
    await db.commit()
    try:
        await run_in_threadpool(_stop, conn, str(job.id), job.kind not in COOPERATIVE)
    except redis.RedisError as e:  # the row says canceled: the worker will not write over it
        log.warning("could not stop job %s: %s", job.id, e)
    await db.refresh(job)
    try:
        await run_in_threadpool(publish, conn, job.id, snapshot(job))
    except redis.RedisError:
        pass
    return job


async def stop_project_jobs(db: AsyncSession, conn: redis.Redis, project_id: uuid.UUID) -> None:
    """Before a project is deleted: nothing should keep working on it."""
    rows = (
        await db.execute(
            select(Job.id, Job.kind).where(Job.project_id == project_id, Job.status.in_(LIVE))
        )
    ).all()
    for job_id, kind in rows:
        try:  # a render notices its row is gone and stops by itself, cleaning up
            await run_in_threadpool(_stop, conn, str(job_id), kind not in COOPERATIVE)
        except redis.RedisError as e:
            log.warning("could not stop job %s: %s", job_id, e)


# --- sync results ----------------------------------------------------------------------------


async def list_syncs(db: AsyncSession, user: User, project_id: uuid.UUID) -> list[SyncRun]:
    await projects_svc.get_project(db, user, project_id)
    q = select(SyncRun).where(SyncRun.project_id == project_id).order_by(SyncRun.number.desc())
    return list((await db.scalars(q)).all())


async def get_sync(db: AsyncSession, user: User, project_id: uuid.UUID, number: int) -> SyncRun:
    await projects_svc.get_project(db, user, project_id)
    run = await db.scalar(
        select(SyncRun).where(SyncRun.project_id == project_id, SyncRun.number == number)
    )
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "sync not found")
    return run


async def list_anchor_sets(db: AsyncSession, user: User, project_id: uuid.UUID) -> list[AnchorSet]:
    await projects_svc.get_project(db, user, project_id)
    q = (
        select(AnchorSet)
        .where(AnchorSet.project_id == project_id)
        .order_by(AnchorSet.version.desc())
    )
    return list((await db.scalars(q)).all())


async def get_anchor_set(
    db: AsyncSession, user: User, project_id: uuid.UUID, version: int
) -> AnchorSet:
    await projects_svc.get_project(db, user, project_id)
    found = await db.scalar(
        select(AnchorSet).where(AnchorSet.project_id == project_id, AnchorSet.version == version)
    )
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "anchors not found")
    return found
