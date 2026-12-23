"""Jobs (sync, validation), their live events, and what a sync leaves: runs, reports,
anchors. Mounted under /api with the other routes."""

import json
import uuid

import redis
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import current_user
from app.config import Settings
from app.db import get_session
from app.deps import get_app_settings, get_redis, get_storage
from app.models import Job, User
from app.schemas import AnchorSetRead, AnchorSetSummary, JobRead, SyncRunRead
from app.services import jobs as svc
from app.services.events import job_stream, json_event
from app.services.storage import Storage

router = APIRouter()

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


def job_read(job: Job) -> JobRead:
    out = JobRead.model_validate(job)
    out.events = f"/api/jobs/{job.id}/events"
    return out


@router.post(
    "/projects/{project_id}/sync",
    response_model=JobRead,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["sync"],
)
async def start_sync(
    project_id: uuid.UUID,
    response: Response,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    conn: redis.Redis = Depends(get_redis),
    settings: Settings = Depends(get_app_settings),
):
    """Queues a sync of the project's current score and audio. One per project at a time:
    while one is queued or running, this returns it (200) instead of starting another."""
    job, created = await svc.start_sync(db, conn, settings, user, project_id)
    if not created:
        response.status_code = status.HTTP_200_OK
    return job_read(job)


@router.get("/projects/{project_id}/jobs", response_model=list[JobRead], tags=["jobs"])
async def list_jobs(
    project_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
):
    return [job_read(j) for j in await svc.list_jobs(db, user, project_id)]


@router.get("/jobs/{job_id}", response_model=JobRead, tags=["jobs"])
async def get_job(
    job_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
):
    return job_read(await svc.get_job(db, user, job_id))


@router.get("/jobs/{job_id}/events", tags=["jobs"], response_class=StreamingResponse)
async def job_events(
    job_id: uuid.UUID,
    request: Request,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
):
    """Server-sent events: `event: job` with the job's state as JSON (`status`, `stage`,
    `progress` from 0 to 1, `terminal`...), first the current one, then every change. The
    stream ends when the job does; a client should close on `terminal: true` (an
    EventSource would otherwise reconnect and get the final state again)."""
    await svc.get_job(db, user, job_id)
    return StreamingResponse(
        job_stream(request.app, job_id, json_event),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


@router.post("/jobs/{job_id}/cancel", response_model=JobRead, tags=["jobs"])
async def cancel_job(
    job_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    conn: redis.Redis = Depends(get_redis),
):
    """Takes a queued job out of the queue, or stops a running one. A finished job is
    returned as it is."""
    return job_read(await svc.cancel(db, conn, user, job_id))


@router.get("/projects/{project_id}/syncs", response_model=list[SyncRunRead], tags=["sync"])
async def list_syncs(
    project_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
):
    return await svc.list_syncs(db, user, project_id)


@router.get("/projects/{project_id}/syncs/{number}", response_model=SyncRunRead, tags=["sync"])
async def get_sync(
    project_id: uuid.UUID,
    number: int,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
):
    return await svc.get_sync(db, user, project_id, number)


@router.get("/projects/{project_id}/syncs/{number}/report", tags=["sync"])
async def sync_report(
    project_id: uuid.UUID,
    number: int,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
):
    """The core's `report_data` (attacks, onsets, anchors, speed, stretches to check)."""
    run = await svc.get_sync(db, user, project_id, number)
    data = await storage.read(run.report_key)
    if data is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "report missing from the storage")
    return Response(data, media_type="application/json")


@router.get(
    "/projects/{project_id}/anchors", response_model=list[AnchorSetSummary], tags=["anchors"]
)
async def list_anchors(
    project_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
):
    return await svc.list_anchor_sets(db, user, project_id)


@router.get(
    "/projects/{project_id}/anchors/{version}", response_model=AnchorSetRead, tags=["anchors"]
)
async def get_anchors(
    project_id: uuid.UUID,
    version: int,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
):
    return await svc.get_anchor_set(db, user, project_id, version)


@router.get("/projects/{project_id}/anchors/{version}/download", tags=["anchors"])
async def download_anchors(
    project_id: uuid.UUID,
    version: int,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
):
    """The anchors as the `.anchors.json` file the command line reads (`render --anchors`)."""
    found = await svc.get_anchor_set(db, user, project_id, version)
    return Response(
        json.dumps(found.anchors, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="anchors-v{version}.json"'},
    )
