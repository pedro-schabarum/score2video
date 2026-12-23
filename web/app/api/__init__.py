"""JSON API, mounted under /api."""

import uuid

import redis
import score2video
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

import app
from app.api.editor import router as editor_router
from app.api.jobs import router as jobs_router
from app.api.renders import router as renders_router
from app.auth import UserRead, backend, current_user, fastapi_users
from app.config import Settings
from app.db import get_session
from app.deps import get_app_settings, get_redis, get_storage
from app.models import AssetStatus, User
from app.schemas import (
    AssetRead,
    DownloadLink,
    ProjectCreate,
    ProjectRead,
    ProjectUpdate,
    UploadRequest,
    UploadTicket,
)
from app.services import jobs as jobs_svc
from app.services import projects as svc
from app.services.storage import Storage

router = APIRouter(prefix="/api")
router.include_router(fastapi_users.get_auth_router(backend), prefix="/auth", tags=["auth"])
router.include_router(
    fastapi_users.get_users_router(UserRead, UserRead), prefix="/users", tags=["users"]
)


@router.get("/health", tags=["meta"])
async def health(
    request: Request,
    db: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
) -> dict:
    try:
        await db.execute(text("select 1"))
        db_ok = True
    except Exception:  # noqa: BLE001  (health reports, never raises)
        db_ok = False
    storage_ok = await storage.ping()
    try:
        redis_ok = bool(await request.app.state.aredis.ping())
    except Exception:  # noqa: BLE001
        redis_ok = False
    return {
        "status": "ok" if db_ok and storage_ok and redis_ok else "degraded",
        "database": db_ok,
        "storage": storage_ok,
        "redis": redis_ok,
        "core_version": score2video.__version__,
        "web_version": app.__version__,
    }


projects = APIRouter(prefix="/projects", tags=["projects"])


@projects.get("", response_model=list[ProjectRead])
async def list_projects(
    user: User = Depends(current_user), db: AsyncSession = Depends(get_session)
):
    return await svc.list_projects(db, user)


@projects.post("", response_model=ProjectRead, status_code=status.HTTP_201_CREATED)
async def create_project(
    data: ProjectCreate,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
):
    return await svc.create_project(db, user, data)


@projects.get("/{project_id}", response_model=ProjectRead)
async def get_project(
    project_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
):
    return await svc.get_project(db, user, project_id)


@projects.patch("/{project_id}", response_model=ProjectRead)
async def update_project(
    project_id: uuid.UUID,
    data: ProjectUpdate,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
):
    return await svc.update_project(db, user, project_id, data)


@projects.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
    conn: redis.Redis = Depends(get_redis),
):
    await svc.get_project(db, user, project_id)  # 404 before stopping anything
    await jobs_svc.stop_project_jobs(db, conn, project_id)
    await svc.delete_project(db, storage, user, project_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@projects.post(
    "/{project_id}/uploads", response_model=UploadTicket, status_code=status.HTTP_201_CREATED
)
async def start_upload(
    project_id: uuid.UUID,
    req: UploadRequest,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
    settings: Settings = Depends(get_app_settings),
):
    asset, post, limit = await svc.start_upload(db, storage, settings, user, project_id, req)
    return UploadTicket(
        asset_id=asset.id,
        url=post.url,
        fields=post.fields,
        max_size=limit,
        expires_in=settings.upload_url_ttl,
    )


@projects.post("/{project_id}/assets/{asset_id}/done", response_model=AssetRead)
async def finish_upload(
    project_id: uuid.UUID,
    asset_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
    settings: Settings = Depends(get_app_settings),
    conn: redis.Redis = Depends(get_redis),
):
    """Then a validation job checks the file (`info` of the score, ffprobe on the audio);
    its outcome lands in the asset's `checked_at`, `check_error` and `meta`."""
    asset, confirmed = await svc.finish_upload(db, storage, settings, user, project_id, asset_id)
    if confirmed:
        project = await svc.get_project(db, user, project_id)
        await jobs_svc.validate(db, conn, settings, project, asset)
    return asset


@projects.get("/{project_id}/assets/{asset_id}/download", response_model=DownloadLink)
async def download_asset(
    project_id: uuid.UUID,
    asset_id: uuid.UUID,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
    settings: Settings = Depends(get_app_settings),
):
    project = await svc.get_project(db, user, project_id)
    asset = next(
        (a for a in project.assets if a.id == asset_id and a.status == AssetStatus.uploaded),
        None,
    )
    if asset is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "asset not found")
    return DownloadLink(
        url=storage.presign_get(asset.key, asset.filename), expires_in=settings.download_url_ttl
    )


router.include_router(projects)
router.include_router(jobs_router)
router.include_router(editor_router)
router.include_router(renders_router)
