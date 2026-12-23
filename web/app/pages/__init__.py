"""HTML pages (Jinja2). They call the same services as the JSON API."""

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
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
from app.db import get_session
from app.models import AssetKind, User
from app.schemas import ProjectCreate
from app.services import projects as svc

templates = Jinja2Templates(directory=Path(__file__).resolve().parent.parent / "templates")
router = APIRouter(include_in_schema=False)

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
    return templates.TemplateResponse(
        request,
        "project.html",
        {
            "user": user,
            "project": project,
            "current": svc.current_assets(project),
            "kinds": UPLOAD_KINDS,
        },
    )
