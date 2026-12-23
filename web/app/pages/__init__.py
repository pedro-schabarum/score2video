"""HTML pages (Jinja2 + HTMX). They call the same services as the JSON API."""

import json
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import redis
from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.security import OAuth2PasswordRequestForm
from fastapi.templating import Jinja2Templates
from fastapi_users.authentication import Strategy
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import (
    COOKIE_NAME,
    UserManager,
    backend,
    get_user_manager,
    optional_user,
    optional_user_token,
)
from app.config import Settings
from app.db import get_session
from app.deps import get_app_settings, get_redis, get_storage
from app.jobs.state import snapshot
from app.models import AssetKind, Job, JobKind, Project, User
from app.schemas import ProjectCreate
from app.services import jobs as jobs_svc
from app.services import projects as svc
from app.services import renders as renders_svc
from app.services.events import job_stream, sse
from app.services.storage import Storage

templates = Jinja2Templates(directory=Path(__file__).resolve().parent.parent / "templates")
router = APIRouter(include_in_schema=False)

TZ = ZoneInfo("America/Sao_Paulo")  # one user for now; per-user zones can come with W5
STAGES = {
    "start": "começando",
    "download": "baixando os arquivos",
    "check": "conferindo o arquivo",
    "engrave": "lendo a partitura",
    "decode": "lendo o áudio",
    "onsets": "achando os ataques",
    "chroma": "comparando as alturas",
    "match": "casando os ataques",
    "finish": "acertando o fim",
    "report": "montando o relatório",
    "editor": "preparando o editor",
    "layout": "diagramando a partitura",
    "frames": "desenhando os quadros",
    "upload": "guardando o vídeo",
    "sync": "sincronizando",
    "done": "pronto",
}
STATUSES = {
    "queued": "na fila",
    "running": "rodando",
    "succeeded": "pronto",
    "failed": "falhou",
    "canceled": "cancelado",
}


def _clock(seconds: float) -> str:
    m, s = divmod(max(seconds, 0.0), 60)
    return f"{int(m)}:{s:04.1f}"


def _asset_meta(meta: dict) -> str:
    if "measures" in meta:
        return f"{meta['measures']} compassos, {_clock(meta['duration'])} no tempo escrito"
    if "codec" in meta:
        return f"{_clock(meta['duration'])}, {meta['codec']}, {meta['sample_rate']} Hz"
    if "width" in meta:
        return f"{meta['width']}×{meta['height']} {meta['format']}"
    return ""


def _when(dt: datetime) -> str:
    return dt.astimezone(TZ).strftime("%d/%m %H:%M")


templates.env.filters.update(
    stage=lambda s: STAGES.get(s, s),
    job_status=lambda s: STATUSES.get(s, s),
    method=lambda m: {"onsets": "ataques", "chroma": "croma"}.get(m, m),
    stretch_kind=lambda k: {"unheard": "não ouvidos", "tempo": "salto de tempo"}.get(k, k),
    clock=_clock,
    asset_meta=_asset_meta,
    when=_when,
)


def _is_htmx(request: Request) -> bool:
    return request.headers.get("HX-Request") == "true"


def _fragment(request: Request, name: str, context: dict) -> HTMLResponse:
    return templates.TemplateResponse(request, name, context)


async def _syncs_context(db: AsyncSession, user: User, project: Project) -> dict:
    runs = await jobs_svc.list_syncs(db, user, project.id)
    sets = await jobs_svc.list_anchor_sets(db, user, project.id)
    score = svc.current_assets(project).get(AssetKind.score)
    return {
        "runs": runs,
        "anchor_sets": sets,
        "versions": {a.id: a.version for a in sets},
        "project_id": project.id,
        "current_score_id": score.id if score else None,
    }


UPLOAD_KINDS = [
    (AssetKind.score, "Partitura", "MusicXML (.musicxml, .xml, .mxl)"),
    (AssetKind.audio, "Áudio", "MP3, WAV, FLAC, OGG ou M4A"),
    (AssetKind.art, "Arte", "PNG, JPG ou WEBP (fundo do estilo cinematográfico)"),
]


def _to_login() -> RedirectResponse:
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/", response_class=HTMLResponse)
async def home(user: User | None = Depends(optional_user)):
    return RedirectResponse("/projects" if user else "/login", status_code=303)


@router.get("/login", response_class=HTMLResponse)
async def login_form(request: Request, user: User | None = Depends(optional_user)):
    if user:
        return RedirectResponse("/projects", status_code=303)
    return templates.TemplateResponse(request, "login.html", {"error": None})


@router.post("/login", response_class=HTMLResponse)
async def login(
    request: Request,
    credentials: OAuth2PasswordRequestForm = Depends(),
    manager: UserManager = Depends(get_user_manager),
    strategy: Strategy = Depends(backend.get_strategy),
):
    user = await manager.authenticate(credentials)
    if user is None or not user.is_active:
        return templates.TemplateResponse(
            request,
            "login.html",
            {"error": "E-mail ou senha incorretos.", "email": credentials.username},
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    login_response = await backend.login(strategy, user)
    redirect = RedirectResponse("/projects", status_code=303)
    for value in login_response.headers.getlist("set-cookie"):
        redirect.headers.append("set-cookie", value)
    return redirect


@router.post("/logout")
async def logout(
    user_token=Depends(optional_user_token),
    strategy: Strategy = Depends(backend.get_strategy),
):
    user, token = user_token
    redirect = _to_login()
    if user is not None and token is not None:
        await strategy.destroy_token(token, user)
    redirect.delete_cookie(COOKIE_NAME)
    return redirect


@router.get("/projects", response_class=HTMLResponse)
async def projects_page(
    request: Request,
    user: User | None = Depends(optional_user),
    db: AsyncSession = Depends(get_session),
):
    if user is None:
        return _to_login()
    items = [(p, svc.current_assets(p)) for p in await svc.list_projects(db, user)]
    return templates.TemplateResponse(request, "projects.html", {"user": user, "items": items})


@router.post("/projects/new")
async def create_project_form(
    title: str = Form(...),
    subtitle: str = Form(""),
    author: str = Form(""),
    user: User | None = Depends(optional_user),
    db: AsyncSession = Depends(get_session),
):
    if user is None:
        return _to_login()
    data = ProjectCreate(title=title.strip() or "Sem título", subtitle=subtitle, author=author)
    project = await svc.create_project(db, user, data)
    return RedirectResponse(f"/projects/{project.id}", status_code=303)


@router.get("/projects/{project_id}", response_class=HTMLResponse)
async def project_page(
    request: Request,
    project_id: uuid.UUID,
    user: User | None = Depends(optional_user),
    db: AsyncSession = Depends(get_session),
):
    if user is None:
        return _to_login()
    project = await svc.get_project(db, user, project_id)
    current = svc.current_assets(project)
    jobs = await jobs_svc.list_jobs(db, user, project_id, limit=50)
    checks: dict[str, dict] = {}
    for job in reversed(jobs):  # oldest first: the newest check of an asset wins
        if job.kind == JobKind.validate:
            checks[job.params.get("asset_id", "")] = snapshot(job)
    live_sync = next(
        (j for j in jobs if j.kind == JobKind.sync and not snapshot(j)["terminal"]), None
    )
    blocker = ""
    if AssetKind.score not in current or AssetKind.audio not in current:
        blocker = "Envie a partitura e o áudio primeiro."
    elif current[AssetKind.score].check_error or current[AssetKind.audio].check_error:
        blocker = "A partitura ou o áudio não passou na conferência."
    return templates.TemplateResponse(
        request,
        "project.html",
        {
            "user": user,
            "project": project,
            "current": current,
            "kinds": UPLOAD_KINDS,
            "checks": checks,
            "sync_job": snapshot(live_sync) if live_sync else None,
            "can_sync": not blocker,
            "sync_blocker": blocker,
            "render_count": len(await renders_svc.list_renders(db, user, project_id)),
            **await _syncs_context(db, user, project),
        },
    )


@router.post("/projects/{project_id}/sync")
async def start_sync_form(
    request: Request,
    project_id: uuid.UUID,
    user: User | None = Depends(optional_user),
    db: AsyncSession = Depends(get_session),
    conn: redis.Redis = Depends(get_redis),
    settings: Settings = Depends(get_app_settings),
):
    if user is None:
        return _to_login()
    try:
        job, _ = await jobs_svc.start_sync(db, conn, settings, user, project_id)
    except HTTPException as e:
        if e.status_code == status.HTTP_404_NOT_FOUND or not _is_htmx(request):
            raise
        return _fragment(request, "partials/message.html", {"text": e.detail, "error": True})
    if not _is_htmx(request):
        return RedirectResponse(f"/projects/{project_id}", status_code=303)
    return _fragment(
        request, "partials/job_box.html", {"job": snapshot(job), "project_id": project_id}
    )


async def _project_job(db, user, project_id: uuid.UUID, job_id: uuid.UUID):
    job = await jobs_svc.get_job(db, user, job_id)
    if job.project_id != project_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found")
    return job


@router.get("/projects/{project_id}/jobs/{job_id}/events")
async def job_events_html(
    request: Request,
    project_id: uuid.UUID,
    job_id: uuid.UUID,
    user: User | None = Depends(optional_user),
    db: AsyncSession = Depends(get_session),
):
    """The job as HTML fragments for the HTMX sse extension (`event: job`), then
    `event: done` once it has finished, which closes the connection on the page."""
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)
    await _project_job(db, user, project_id, job_id)
    fragment = templates.get_template("partials/job.html")

    def fmt(state: dict) -> str:
        out = sse("job", fragment.render(job=state, project_id=project_id).strip())
        return out + sse("done", "") if state["terminal"] else out

    return StreamingResponse(
        job_stream(request.app, job_id, fmt),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/projects/{project_id}/jobs/{job_id}/cancel")
async def cancel_job_form(
    request: Request,
    project_id: uuid.UUID,
    job_id: uuid.UUID,
    user: User | None = Depends(optional_user),
    db: AsyncSession = Depends(get_session),
    conn: redis.Redis = Depends(get_redis),
):
    if user is None:
        return _to_login()
    await _project_job(db, user, project_id, job_id)
    job = await jobs_svc.cancel(db, conn, user, job_id)
    if not _is_htmx(request):
        return RedirectResponse(f"/projects/{project_id}", status_code=303)
    return _fragment(request, "partials/job.html", {"job": snapshot(job), "project_id": project_id})


@router.get("/projects/{project_id}/syncs", response_class=HTMLResponse)
async def syncs_fragment(
    request: Request,
    project_id: uuid.UUID,
    user: User | None = Depends(optional_user),
    db: AsyncSession = Depends(get_session),
):
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)
    project = await svc.get_project(db, user, project_id)
    return _fragment(request, "partials/syncs.html", await _syncs_context(db, user, project))


@router.get("/projects/{project_id}/syncs/{number}", response_class=HTMLResponse)
async def sync_page(
    request: Request,
    project_id: uuid.UUID,
    number: int,
    user: User | None = Depends(optional_user),
    db: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
):
    if user is None:
        return _to_login()
    project = await svc.get_project(db, user, project_id)
    run = await jobs_svc.get_sync(db, user, project_id, number)
    raw = await storage.read(run.report_key)
    stretches = json.loads(raw)["stretches"] if raw else []
    sets = {a.id: a.version for a in await jobs_svc.list_anchor_sets(db, user, project_id)}
    score = svc.current_assets(project).get(AssetKind.score)
    return templates.TemplateResponse(
        request,
        "sync.html",
        {
            "user": user,
            "project": project,
            "run": run,
            "stretches": stretches,
            "anchor_version": sets.get(run.anchor_set_id),
            "stale": score is None or score.id != run.score_asset_id,
        },
    )


@router.get("/projects/{project_id}/editor", response_class=HTMLResponse)
async def editor_page(
    request: Request,
    project_id: uuid.UUID,
    v: int | None = None,
    t: float | None = None,
    user: User | None = Depends(optional_user),
    db: AsyncSession = Depends(get_session),
):
    """The anchor editor. Everything it shows comes from the JSON API (`/api/.../editor`):
    `v` picks the version of the anchors (default: the newest), `t` where to start (s)."""
    if user is None:
        return _to_login()
    project = await svc.get_project(db, user, project_id)
    return templates.TemplateResponse(
        request,
        "editor.html",
        {"user": user, "project": project, "version": v, "start": t},
    )


def _size(n: int | None) -> str:
    if not n:
        return ""
    return f"{n / 1048576:.1f} MB" if n >= 1048576 else f"{n / 1024:.0f} kB"


templates.env.filters.update(filesize=_size)

LAYOUTS = {
    "pages": "páginas",
    "scroll": "rolagem",
    "slide": "fita parada",
    "stack": "pilha (vertical)",
}
templates.env.filters.update(
    layout=lambda v: LAYOUTS.get(v, v),
    style=lambda v: {"plain": "simples", "cinematic": "cinematográfico"}.get(v, v),
)


async def _renders_context(db: AsyncSession, user: User, project: Project) -> dict:
    items = []
    for r in await renders_svc.list_renders(db, user, project.id):
        job = await db.get(Job, r.job_id) if r.job_id else None
        items.append((r, snapshot(job) if job else None))
    return {"renders": items, "project_id": project.id}


@router.get("/projects/{project_id}/render", response_class=HTMLResponse)
async def render_page(
    request: Request,
    project_id: uuid.UUID,
    user: User | None = Depends(optional_user),
    db: AsyncSession = Depends(get_session),
):
    """The video: options, a preview, the render with its progress, and the videos made."""
    if user is None:
        return _to_login()
    project = await svc.get_project(db, user, project_id)
    current = svc.current_assets(project)
    score = current.get(AssetKind.score)
    sets = [
        a
        for a in await jobs_svc.list_anchor_sets(db, user, project_id)
        if score is not None and a.score_asset_id == score.id
    ]
    blocker = ""
    if AssetKind.score not in current or AssetKind.audio not in current:
        blocker = "Envie a partitura e o áudio primeiro."
    elif any(
        a.check_error or a.checked_at is None
        for a in (current[AssetKind.score], current[AssetKind.audio])
    ):
        blocker = "A partitura ou o áudio não passou (ou ainda está na) conferência."
    art = current.get(AssetKind.art)
    audio = current.get(AssetKind.audio)
    return templates.TemplateResponse(
        request,
        "render.html",
        {
            "user": user,
            "project": project,
            "anchor_sets": sets,
            "has_art": art is not None and not art.check_error and art.checked_at is not None,
            "duration": (audio.meta.get("duration") if audio else None) or 0,
            "blocker": blocker,
            **await _renders_context(db, user, project),
        },
    )


@router.get("/projects/{project_id}/renders", response_class=HTMLResponse)
async def renders_fragment(
    request: Request,
    project_id: uuid.UUID,
    user: User | None = Depends(optional_user),
    db: AsyncSession = Depends(get_session),
):
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED)
    project = await svc.get_project(db, user, project_id)
    return _fragment(request, "partials/renders.html", await _renders_context(db, user, project))


# The report is HTML made by the core from the data; it has no scripts, and this keeps it so.
REPORT_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"


@router.get("/projects/{project_id}/syncs/{number}/report.html")
async def sync_report_html(
    project_id: uuid.UUID,
    number: int,
    user: User | None = Depends(optional_user),
    db: AsyncSession = Depends(get_session),
    storage: Storage = Depends(get_storage),
):
    if user is None:
        return _to_login()
    run = await jobs_svc.get_sync(db, user, project_id, number)
    data = await storage.read(run.report_html_key)
    if data is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "report missing from the storage")
    return Response(
        data,
        media_type="text/html; charset=utf-8",
        headers={"Content-Security-Policy": REPORT_CSP, "X-Frame-Options": "SAMEORIGIN"},
    )
