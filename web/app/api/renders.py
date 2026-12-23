"""Previews and videos (W4). Mounted under /api with the other routes."""

import uuid

import redis
from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.jobs import job_read
from app.auth import current_user
from app.config import Settings
from app.db import get_session
from app.deps import get_app_settings, get_redis, get_storage
from app.models import Job, JobKind, JobStatus, Render, User
from app.schemas import JobRead, RenderRead, RenderRequest
from app.services import jobs as jobs_svc
from app.services import projects as projects_svc
from app.services import renders as svc
from app.services.storage import Storage

router = APIRouter(tags=["render"])


async def render_read(db: AsyncSession, render: Render) -> RenderRead:
    out = RenderRead.model_validate(render)
    out.ready = render.video_key is not None
    if render.job_id is not None:
        job = await db.get(Job, render.job_id)
        if job is not None:
            out.job = job_read(job)
    return out


@router.post(
    "/projects/{project_id}/previews",
    response_model=JobRead,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_preview(
    project_id: uuid.UUID,
    req: RenderRequest,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    conn: redis.Redis = Depends(get_redis),
    settings: Settings = Depends(get_app_settings),
):
    """One frame of the video at `at` seconds of the recording, with these options. When the
    job succeeds, its `result.url` is the PNG."""
    return job_read(await svc.start_preview(db, conn, settings, user, project_id, req))


@router.get("/projects/{project_id}/previews/{job_id}")
async def preview_image(
    project_id: uuid.UUID,
    job_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
):
    job = await jobs_svc.get_job(db, user, job_id)
    if job.project_id != project_id or job.kind != JobKind.preview:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "preview not found")
    data = None
    if job.status == JobStatus.succeeded:
        data = await storage.read(job.result.get("key", ""))
    if data is None:  # still running, failed, or replaced by a newer preview
        raise HTTPException(status.HTTP_404_NOT_FOUND, "preview not found")
    return Response(
        data, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"}
    )


@router.post("/projects/{project_id}/renders", response_model=RenderRead)
async def start_render(
    project_id: uuid.UUID,
    req: RenderRequest,
    response: Response,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    conn: redis.Redis = Depends(get_redis),
    settings: Settings = Depends(get_app_settings),
):
    """Queues the video (202). One per project at a time: while one is queued or being made,
    this returns it (200) instead."""
    render, _, created = await svc.start_render(db, conn, settings, user, project_id, req)
    response.status_code = status.HTTP_202_ACCEPTED if created else status.HTTP_200_OK
    return await render_read(db, render)


@router.get("/projects/{project_id}/renders", response_model=list[RenderRead])
async def list_renders(
    project_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
):
    return [await render_read(db, r) for r in await svc.list_renders(db, user, project_id)]


@router.get("/projects/{project_id}/renders/{number}", response_model=RenderRead)
async def get_render(
    project_id: uuid.UUID,
    number: int,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
):
    return await render_read(db, await svc.get_render(db, user, project_id, number))


async def _ready(db, user, project_id, number) -> Render:
    found = await svc.get_render(db, user, project_id, number)
    if found.video_key is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "the video is not ready")
    return found


@router.get("/projects/{project_id}/renders/{number}/video")
async def render_video(
    project_id: uuid.UUID,
    number: int,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
):
    """For a <video> element: redirects to the file in the storage, shown inline."""
    found = await _ready(db, user, project_id, number)
    return RedirectResponse(
        storage.presign_media(found.video_key),
        status_code=status.HTTP_307_TEMPORARY_REDIRECT,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/projects/{project_id}/renders/{number}/download")
async def render_download(
    project_id: uuid.UUID,
    number: int,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
):
    """Redirects to a short-lived link that downloads the MP4."""
    found = await _ready(db, user, project_id, number)
    project = await projects_svc.get_project(db, user, project_id)
    return RedirectResponse(
        storage.presign_get(found.video_key, svc.video_name(project, found)),
        status_code=status.HTTP_307_TEMPORARY_REDIRECT,
        headers={"Cache-Control": "no-store"},
    )


@router.delete("/projects/{project_id}/renders/{number}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_render(
    project_id: uuid.UUID,
    number: int,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    conn: redis.Redis = Depends(get_redis),
    storage: Storage = Depends(get_storage),
):
    """Stops the video if it is still being made and removes the file."""
    await svc.delete_render(db, conn, storage, user, project_id, number)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
