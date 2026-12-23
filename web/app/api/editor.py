"""The anchor editor's data (W3): what it shows, its big files, the audio, and saving a new
version of the anchors. Mounted under /api with the other routes."""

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
from app.jobs.state import LIVE
from app.models import JobKind, User
from app.schemas import AnchorSetCreate, AnchorSetRead, JobRead
from app.services import editor as svc
from app.services import jobs as jobs_svc
from app.services import projects as projects_svc
from app.services.storage import Storage

router = APIRouter(tags=["editor"])


@router.get("/projects/{project_id}/editor")
async def editor_data(
    project_id: uuid.UUID,
    version: int | None = None,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
) -> dict:
    """The anchors of `version` (default: the newest; none yet = start from scratch), the
    onsets and unheard attacks of the sync they come from, and where to get the pages, the
    waveform and the audio. 409 with `detail.code`: `missing`, `refused`, `stale`, or
    `prepare` (POST .../editor/prepare, then ask again once its jobs are done)."""
    return await svc.editor_data(db, storage, user, project_id, version)


@router.post("/projects/{project_id}/editor/prepare", response_model=list[JobRead])
async def prepare(
    project_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    conn: redis.Redis = Depends(get_redis),
    settings: Settings = Depends(get_app_settings),
):
    """Checks again the score and audio that were checked before the editor existed, which
    makes its files. A check already running for one of them is returned instead."""
    project = await projects_svc.get_project(db, user, project_id)
    live = {
        j.params.get("asset_id"): j
        for j in await jobs_svc.list_jobs(db, user, project_id, limit=50)
        if j.kind == JobKind.validate and j.status in LIVE
    }
    out = []
    for asset in svc.to_prepare(project):
        job = live.get(str(asset.id)) or await jobs_svc.validate(db, conn, settings, project, asset)
        out.append(job_read(job))
    return out


@router.get("/projects/{project_id}/editor/files/{asset_id}/{part}")
async def editor_file(
    project_id: uuid.UUID,
    asset_id: uuid.UUID,
    part: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
):
    """`score` (engraved pages + the core's `score_map`) or `peaks` (waveform). Fixed for
    an asset id, so the browser keeps them."""
    key = await svc.editor_file(db, user, project_id, asset_id, part)
    data = await storage.read(key)
    if data is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file missing from the storage")
    return Response(
        data,
        media_type="application/json",
        headers={"Cache-Control": "private, max-age=86400, immutable"},
    )


@router.get("/projects/{project_id}/editor/audio/{asset_id}")
async def editor_audio(
    project_id: uuid.UUID,
    asset_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
):
    """Redirects to a fresh pre-signed URL of the recording (the file never passes through
    the API; the browser asks for ranges of it as the person seeks)."""
    asset = await svc.current_audio(db, user, project_id, asset_id)
    return RedirectResponse(
        storage.presign_media(asset.key),
        status_code=status.HTTP_307_TEMPORARY_REDIRECT,
        headers={"Cache-Control": "no-store"},
    )


@router.post(
    "/projects/{project_id}/anchors",
    response_model=AnchorSetRead,
    status_code=status.HTTP_201_CREATED,
    tags=["anchors"],
)
async def save_anchors(
    project_id: uuid.UUID,
    data: AnchorSetCreate,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
):
    """Saves the anchors as a new manual version (versions never change). 422 says which
    anchor is wrong; 409 `stale` when the parent version belongs to a replaced score."""
    return await svc.save_anchors(db, storage, user, project_id, data.parent_version, data.anchors)
