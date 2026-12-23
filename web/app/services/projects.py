"""Project and asset rules. Every query is scoped to the owner: someone else's
project behaves exactly like one that does not exist (404)."""

import uuid
from datetime import UTC, datetime
from pathlib import PurePosixPath

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.models import Asset, AssetKind, AssetStatus, Project, User
from app.schemas import ProjectCreate, ProjectUpdate, UploadRequest
from app.services.storage import Storage

# The content type comes from the extension, never from the browser (which
# sends nothing useful for .musicxml).
EXTENSIONS: dict[AssetKind, dict[str, str]] = {
    AssetKind.score: {
        ".musicxml": "application/vnd.recordare.musicxml+xml",
        ".xml": "application/xml",
        ".mxl": "application/vnd.recordare.musicxml",
    },
    AssetKind.audio: {
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".flac": "audio/flac",
        ".ogg": "audio/ogg",
        ".m4a": "audio/mp4",
    },
    AssetKind.art: {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    },
}


def derived_keys(asset: Asset) -> list[str]:
    """Storage objects made from an asset by its validation (the anchor editor's files),
    removed with it."""
    return [k for k in (asset.meta.get("editor_key"), asset.meta.get("peaks_key")) if k]


def max_size(settings: Settings, kind: AssetKind) -> int:
    mb = {
        AssetKind.score: settings.max_score_mb,
        AssetKind.audio: settings.max_audio_mb,
        AssetKind.art: settings.max_art_mb,
    }[kind]
    return mb * 1024 * 1024


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "project not found")


async def list_projects(db: AsyncSession, user: User) -> list[Project]:
    q = (
        select(Project)
        .where(Project.owner_id == user.id)
        .options(selectinload(Project.assets))
        .order_by(Project.created_at.desc())
    )
    return list((await db.scalars(q)).all())


async def get_project(db: AsyncSession, user: User, project_id: uuid.UUID) -> Project:
    q = (
        select(Project)
        .where(Project.id == project_id, Project.owner_id == user.id)
        .options(selectinload(Project.assets))
    )
    project = await db.scalar(q)
    if project is None:
        raise _not_found()
    return project


async def create_project(db: AsyncSession, user: User, data: ProjectCreate) -> Project:
    project = Project(owner_id=user.id, **data.model_dump())
    db.add(project)
    await db.commit()
    return await get_project(db, user, project.id)


async def update_project(
    db: AsyncSession, user: User, project_id: uuid.UUID, data: ProjectUpdate
) -> Project:
    project = await get_project(db, user, project_id)
    for field, value in data.model_dump(exclude_unset=True).items():
        if value is not None:
            setattr(project, field, value)
    await db.commit()
    return await get_project(db, user, project_id)


async def delete_project(
    db: AsyncSession, storage: Storage, user: User, project_id: uuid.UUID
) -> None:
    project = await get_project(db, user, project_id)
    keys = [a.key for a in project.assets]
    await db.delete(project)
    await db.commit()
    await storage.delete(*keys)
    await storage.delete_prefix(f"projects/{project_id}/")  # reports, and anything else


async def start_upload(
    db: AsyncSession,
    storage: Storage,
    settings: Settings,
    user: User,
    project_id: uuid.UUID,
    req: UploadRequest,
):
    """Creates a pending asset and returns it with a pre-signed form."""
    project = await get_project(db, user, project_id)
    allowed = EXTENSIONS.get(req.kind)
    if allowed is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"{req.kind} is not uploaded")
    ext = PurePosixPath(req.filename.replace("\\", "/")).suffix.lower()
    if ext not in allowed:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"{req.kind}: expected one of {', '.join(sorted(allowed))}",
        )
    limit = max_size(settings, req.kind)
    if req.size > limit:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"{req.kind}: at most {limit // (1024 * 1024)} MB",
        )

    asset_id = uuid.uuid4()
    asset = Asset(
        id=asset_id,
        project_id=project.id,
        kind=req.kind,
        key=f"projects/{project.id}/{req.kind.value}/{asset_id}{ext}",
        filename=PurePosixPath(req.filename.replace("\\", "/")).name,
        content_type=allowed[ext],
    )
    db.add(asset)
    await db.commit()
    post = storage.presign_post(asset.key, asset.content_type, limit)
    return asset, post, limit


async def finish_upload(
    db: AsyncSession,
    storage: Storage,
    settings: Settings,
    user: User,
    project_id: uuid.UUID,
    asset_id: uuid.UUID,
) -> Asset:
    """Checks that the file arrived, marks it uploaded and drops the older asset of the
    same kind (row and object). Returns (asset, confirmed now); a repeated call is a no-op."""
    project = await get_project(db, user, project_id)
    asset = next((a for a in project.assets if a.id == asset_id), None)
    if asset is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "asset not found")
    if asset.status == AssetStatus.uploaded:
        return asset, False

    info = await storage.head(asset.key)
    if info is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "file not in the storage yet")
    if info.size > max_size(settings, asset.kind):
        # The pre-signed policy should have refused it; never trust that alone.
        await storage.delete(asset.key)
        await db.delete(asset)
        await db.commit()
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "file too large")

    asset.status = AssetStatus.uploaded
    asset.size = info.size
    asset.etag = info.etag
    asset.uploaded_at = datetime.now(UTC)

    older = [
        a
        for a in project.assets
        if a.kind == asset.kind and a.id != asset.id and a.status == AssetStatus.uploaded
    ]
    for a in older:
        await db.delete(a)
    await db.commit()
    await storage.delete(*(k for a in older for k in (a.key, *derived_keys(a))))
    await db.refresh(asset)
    return asset, True


def current_assets(project: Project) -> dict[AssetKind, Asset]:
    """The uploaded asset of each kind (the newest, if a stale one survived)."""
    out: dict[AssetKind, Asset] = {}
    for a in project.assets:
        if a.status == AssetStatus.uploaded:
            prev = out.get(a.kind)
            if prev is None or (a.uploaded_at or a.created_at) >= (
                prev.uploaded_at or prev.created_at
            ):
                out[a.kind] = a
    return out
