"""Previews and renders (W4): checking what to render with, and the videos of a project.

The options are the core's `RenderOptions` (one field per flag of `score2video render`),
checked here by the core itself. A few are the server's, never the page's: the artwork
(`background`, a path on the worker: the project's art is used when asked), the number of
frame processes (`jobs`) and `auto_sync` (anchors come from the project's versions)."""

import uuid
from datetime import UTC, datetime

import redis
from fastapi import HTTPException, status
from score2video import api as core
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import AnchorSet, Asset, AssetKind, Job, JobKind, Project, Render, User
from app.schemas import RenderRequest
from app.services import jobs as jobs_svc
from app.services import projects as projects_svc
from app.services.storage import Storage

SERVER_OPTIONS = frozenset({"background", "jobs", "auto_sync"})
MAX_SIDE = 3840
MAX_FPS = 60
MAX_CARD = 30.0  # seconds of opening or closing card
MAX_CREDITS = 12
MAX_TEXT = 200


def _bad(message: str) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, message)


def check_options(options: dict) -> dict:
    """The options as the core reads them (`RenderOptions.to_dict`), or 422 saying why not."""
    given = sorted(SERVER_OPTIONS & set(options))
    if given:
        raise _bad(f"opções definidas pelo servidor, não pela página: {', '.join(given)}")
    try:
        opts = core.RenderOptions.from_dict(options)
    except (TypeError, ValueError) as e:
        raise _bad(f"opções inválidas: {e}") from None
    w, h = opts.size
    if max(w, h) > MAX_SIDE:
        raise _bad(f"o vídeo pode ter no máximo {MAX_SIDE} px de lado")
    if not 1 <= opts.fps <= MAX_FPS:
        raise _bad(f"fps entre 1 e {MAX_FPS}")
    if not 0 <= opts.intro <= MAX_CARD or not 0 <= opts.outro <= MAX_CARD:
        raise _bad(f"abertura e fechamento: de 0 a {MAX_CARD:g} s")
    if len(opts.credits) > MAX_CREDITS:
        raise _bad(f"no máximo {MAX_CREDITS} linhas de créditos")
    texts = [opts.title, opts.subtitle, opts.author, opts.accent, *opts.credits]
    if any(t is not None and len(str(t)) > MAX_TEXT for t in texts):
        raise _bad(f"textos de até {MAX_TEXT} caracteres")
    if not 10 <= opts.crf <= 40:
        raise _bad("crf entre 10 e 40")
    if (opts.start is not None and opts.start < 0) or (opts.end is not None and opts.end <= 0):
        raise _bad("o trecho (de/até) precisa de tempos positivos")
    if opts.scale is not None and not 20 <= opts.scale <= 300:
        raise _bad("escala entre 20 e 300%")
    return opts.to_dict()


async def _resolve(
    db: AsyncSession, project: Project, req: RenderRequest
) -> tuple[Asset, Asset, Asset | None, AnchorSet | None]:
    """Score, audio, artwork and anchors the request means, all of the current files."""
    current = projects_svc.current_assets(project)
    score, audio = current.get(AssetKind.score), current.get(AssetKind.audio)
    if score is None or audio is None:
        missing = " e ".join(
            label for a, label in ((score, "a partitura"), (audio, "o áudio")) if a is None
        )
        raise HTTPException(status.HTTP_409_CONFLICT, f"falta enviar {missing}")
    for a in (score, audio):
        if a.check_error:
            raise HTTPException(status.HTTP_409_CONFLICT, f"{a.filename}: {a.check_error}")
        if a.checked_at is None:
            raise HTTPException(status.HTTP_409_CONFLICT, f"{a.filename}: ainda em conferência")
    art = current.get(AssetKind.art)
    use_art = req.use_art and req.options.get("style") == "cinematic" and art is not None
    if use_art and (art.check_error or art.checked_at is None):
        raise HTTPException(status.HTTP_409_CONFLICT, f"{art.filename}: a arte não foi conferida")
    anchors = None
    if req.use_anchors:
        q = select(AnchorSet).where(AnchorSet.project_id == project.id)
        if req.anchor_version is None:  # the newest made for this score; none = as written
            anchors = await db.scalar(
                q.where(AnchorSet.score_asset_id == score.id).order_by(AnchorSet.version.desc())
            )
        else:
            anchors = await db.scalar(q.where(AnchorSet.version == req.anchor_version))
            if anchors is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "anchors not found")
            if anchors.score_asset_id != score.id:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    f"as âncoras v{anchors.version} são de uma partitura que já foi trocada",
                )
    return score, audio, art if use_art else None, anchors


def _params(score, audio, art, anchors, options: dict) -> dict:
    return {
        "score_asset_id": str(score.id),
        "audio_asset_id": str(audio.id),
        "art_asset_id": str(art.id) if art else None,
        "anchor_set_id": str(anchors.id) if anchors else None,
        "options": options,
    }


def _with_project_texts(options: dict, project: Project) -> dict:
    """Title, subtitle and author default to the project's (cinematic cards and header)."""
    out = dict(options)
    for name in ("title", "subtitle", "author"):
        if out.get(name) is None and getattr(project, name):
            out[name] = getattr(project, name)
    return out


async def start_preview(
    db: AsyncSession,
    conn: redis.Redis,
    settings: Settings,
    user: User,
    project_id: uuid.UUID,
    req: RenderRequest,
) -> Job:
    project = await projects_svc.get_project(db, user, project_id)
    options = check_options(_with_project_texts(req.options, project))
    score, audio, art, anchors = await _resolve(db, project, req)
    if req.at is None or req.at < 0:
        raise _bad("diga em que segundo da gravação fica a prévia")
    params = _params(score, audio, art, anchors, options) | {"at": req.at}
    return await jobs_svc.create(db, conn, settings, project, JobKind.preview, params)


async def start_render(
    db: AsyncSession,
    conn: redis.Redis,
    settings: Settings,
    user: User,
    project_id: uuid.UUID,
    req: RenderRequest,
) -> tuple[Render, Job, bool]:
    """(render, job, created). One video at a time per project: asking again while one is
    queued or making returns it."""
    project = await projects_svc.get_project(db, user, project_id)
    options = check_options(_with_project_texts(req.options, project))
    score, audio, art, anchors = await _resolve(db, project, req)
    running = await jobs_svc.live_job(db, project.id, JobKind.render)
    if running is not None:
        found = await db.scalar(select(Render).where(Render.job_id == running.id))
        if found is not None:
            return found, running, False
    for attempt in range(5):  # two requests at once: numbers collide
        number = (
            await db.scalar(select(func.max(Render.number)).where(Render.project_id == project.id))
            or 0
        ) + 1
        render = Render(
            project_id=project.id,
            number=number,
            anchor_set_id=anchors.id if anchors else None,
            anchor_version=anchors.version if anchors else None,
            score_asset_id=score.id,
            audio_asset_id=audio.id,
            art_asset_id=art.id if art else None,
            options=options,
            created_at=datetime.now(UTC),
        )
        db.add(render)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            if attempt == 4:
                raise
            continue
        break
    params = _params(score, audio, art, anchors, options) | {"render_id": str(render.id)}
    job = await jobs_svc.create(db, conn, settings, project, JobKind.render, params)
    render.job_id = job.id
    await db.commit()
    await db.refresh(render)
    return render, job, True


async def list_renders(db: AsyncSession, user: User, project_id: uuid.UUID) -> list[Render]:
    await projects_svc.get_project(db, user, project_id)
    q = select(Render).where(Render.project_id == project_id).order_by(Render.number.desc())
    return list((await db.scalars(q)).all())


async def get_render(db: AsyncSession, user: User, project_id: uuid.UUID, number: int) -> Render:
    await projects_svc.get_project(db, user, project_id)
    found = await db.scalar(
        select(Render).where(Render.project_id == project_id, Render.number == number)
    )
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "render not found")
    return found


async def delete_render(
    db: AsyncSession,
    conn: redis.Redis,
    storage: Storage,
    user: User,
    project_id: uuid.UUID,
    number: int,
) -> None:
    """Stops it if it is still being made, and removes the video (the row goes too)."""
    found = await get_render(db, user, project_id, number)
    if found.job_id is not None:
        job = await db.get(Job, found.job_id)
        if job is not None:
            await jobs_svc.cancel(db, conn, user, job.id)
    key = found.video_key
    await db.delete(found)
    await db.commit()
    if key:
        await storage.delete(key)


def video_name(project: Project, render: Render) -> str:
    """A file name for the download: the project's title, letters and digits only."""
    title = "".join(c if c.isalnum() or c in " -_" else " " for c in project.title).strip()
    title = " ".join(title.split()) or "video"
    return f"{title} {render.number}.mp4"
