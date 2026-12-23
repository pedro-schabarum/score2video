"""The anchor editor (W3): what it reads, and the anchors it sends back.

The validation job leaves, next to each checked score and audio, the files the editor draws
from (`editor_key`): the engraved pages with the core's `score_map`, and the waveform peaks.
Saving checks the anchors against the score map the same way the core's `build_warp` does,
without loading Verovio in the API process (it only works on the main thread)."""

import json
import math
import uuid
from datetime import UTC, datetime
from itertools import pairwise

from fastapi import HTTPException, status
from score2video.sync import Anchor, anchors_from_json, anchors_to_json
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AnchorOrigin, AnchorSet, Asset, AssetKind, Project, SyncRun, User
from app.services import projects as projects_svc
from app.services.storage import Storage

MAX_ANCHORS = 20_000


def editor_key(project_id: uuid.UUID, asset_id: uuid.UUID, part: str) -> str:
    """`score` (pages + score map) or `peaks` (waveform) of an asset."""
    return f"projects/{project_id}/editor/{asset_id}/{part}.json"


class Conflict(HTTPException):
    """409 with a code the page acts on (`prepare`: run the validation again)."""

    def __init__(self, code: str, message: str):
        super().__init__(status.HTTP_409_CONFLICT, {"code": code, "message": message})


def _label(a: Anchor) -> str:
    return "o fim" if a.measure is None else f"c. {a.measure}, ataque {a.note}"


def check_anchors(items: object, score_map: dict) -> list[dict]:
    """The anchors in the core's JSON, sorted, or 422 saying what is wrong. Same rules as
    the core's `validate_anchors`: each points at an attack of this score, and score and
    audio times both go strictly forward."""

    def bad(message: str) -> HTTPException:
        return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, message)

    if not isinstance(items, list) or not items:
        raise bad("nenhuma âncora")
    if len(items) > MAX_ANCHORS:
        raise bad(f"âncoras demais ({len(items)}; o limite é {MAX_ANCHORS})")
    try:
        anchors = anchors_from_json(items)
    except (ValueError, AttributeError) as e:
        raise bad(f"âncora mal escrita: {e}") from None
    attacks, end = score_map["attacks"], score_map["duration"]
    pairs: list[tuple[float, float, Anchor]] = []
    for a in anchors:
        if not math.isfinite(a.time):
            raise bad(f"tempo inválido em {_label(a)}")
        if a.measure is None:
            pairs.append((end, a.time, a))
            continue
        if not 1 <= a.measure <= len(attacks):
            raise bad(f"o c. {a.measure} não existe (a partitura tem {len(attacks)})")
        times = attacks[a.measure - 1]
        if not 1 <= a.note <= len(times):
            raise bad(f"o c. {a.measure} tem {len(times)} ataques; não há o {a.note}º")
        pairs.append((times[a.note - 1], a.time, a))
    pairs.sort(key=lambda p: (p[0], p[1]))
    for (s0, t0, a0), (s1, t1, a1) in pairwise(pairs):
        if s1 <= s0:
            raise bad(f"duas âncoras no mesmo ponto da partitura ({_label(a1)})")
        if t1 <= t0:
            raise bad(f"{_label(a1)} ({t1:.3f} s) precisa vir depois de {_label(a0)} ({t0:.3f} s)")
    return anchors_to_json([p[2] for p in pairs])


async def read_json(storage: Storage, key: str) -> dict | None:
    raw = await storage.read(key)
    return json.loads(raw) if raw is not None else None


def _ready_assets(project: Project) -> tuple[Asset, Asset]:
    current = projects_svc.current_assets(project)
    score, audio = current.get(AssetKind.score), current.get(AssetKind.audio)
    if score is None or audio is None:
        missing = " e ".join(
            label for a, label in ((score, "a partitura"), (audio, "o áudio")) if a is None
        )
        raise Conflict("missing", f"falta enviar {missing}")
    for a in (score, audio):
        if a.check_error:
            raise Conflict("refused", f"{a.filename}: {a.check_error}")
    if not score.meta.get("editor_key") or not audio.meta.get("peaks_key"):
        raise Conflict("prepare", "a partitura ou o áudio ainda não foi preparado para o editor")
    return score, audio


async def _anchor_set(
    db: AsyncSession, project_id: uuid.UUID, version: int | None
) -> AnchorSet | None:
    q = select(AnchorSet).where(AnchorSet.project_id == project_id)
    if version is None:
        q = q.order_by(AnchorSet.version.desc()).limit(1)
        return await db.scalar(q)
    found = await db.scalar(q.where(AnchorSet.version == version))
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "anchors not found")
    return found


async def _sync_of(db: AsyncSession, anchor_set: AnchorSet) -> SyncRun | None:
    """The sync the anchors come from: theirs, or that of the nearest auto version they were
    edited from."""
    current: AnchorSet | None = anchor_set
    for _ in range(1000):  # a chain of edits; never loops, but never trust that alone
        if current is None:
            return None
        run = await db.scalar(select(SyncRun).where(SyncRun.anchor_set_id == current.id))
        if run is not None:
            return run
        if current.parent_id is None:
            return None
        current = await db.get(AnchorSet, current.parent_id)
    return None


async def editor_data(
    db: AsyncSession, storage: Storage, user: User, project_id: uuid.UUID, version: int | None
) -> dict:
    """Everything the editor shows but the big files (pages and waveform), which it fetches
    from the URLs given here and can cache: they never change for an asset id."""
    project = await projects_svc.get_project(db, user, project_id)
    score, audio = _ready_assets(project)
    found = await _anchor_set(db, project.id, version)
    if found is not None and found.score_asset_id != score.id:
        raise Conflict(
            "stale",
            f"as âncoras v{found.version} são de uma partitura que já foi trocada; "
            "abra a versão mais nova ou sincronize de novo",
        )
    parent = await db.get(AnchorSet, found.parent_id) if found and found.parent_id else None
    sync = None
    run = await _sync_of(db, found) if found is not None else None
    if run is not None and run.audio_asset_id == audio.id and run.score_asset_id == score.id:
        report = await read_json(storage, run.report_key)
        if report is not None:
            sync = {
                "number": run.number,
                "method": run.method,
                "onsets": report["onsets"],
                "unheard": [[a["measure"], a["note"]] for a in report["attacks"] if not a["heard"]],
                "stretches": report["stretches"],
            }
    latest = await db.scalar(
        select(func.max(AnchorSet.version)).where(AnchorSet.project_id == project.id)
    )
    base = f"/api/projects/{project.id}/editor"
    return {
        "project": {"id": str(project.id), "title": project.title},
        "anchor_set": None
        if found is None
        else {
            "id": str(found.id),
            "version": found.version,
            "origin": found.origin.value,
            "parent_version": parent.version if parent else None,
            "created_at": found.created_at.isoformat(),
            "anchors": found.anchors,
        },
        "latest_version": latest,
        "score": {
            "asset_id": str(score.id),
            "filename": score.filename,
            "url": f"{base}/files/{score.id}/score",
        },
        "audio": {
            "asset_id": str(audio.id),
            "filename": audio.filename,
            "duration": audio.meta.get("duration"),
            "src": f"{base}/audio/{audio.id}",
            "peaks_url": f"{base}/files/{audio.id}/peaks",
        },
        "sync": sync,
    }


async def editor_file(
    db: AsyncSession, user: User, project_id: uuid.UUID, asset_id: uuid.UUID, part: str
) -> str:
    """Storage key of an editor file of one of the project's assets (404 otherwise)."""
    project = await projects_svc.get_project(db, user, project_id)
    field = {"score": "editor_key", "peaks": "peaks_key"}.get(part)
    asset = next((a for a in project.assets if a.id == asset_id), None)
    if field is None or asset is None or not asset.meta.get(field):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
    return asset.meta[field]


async def current_audio(db: AsyncSession, user: User, project_id: uuid.UUID, asset_id) -> Asset:
    project = await projects_svc.get_project(db, user, project_id)
    asset = next((a for a in project.assets if a.id == asset_id), None)
    if asset is None or asset.kind != AssetKind.audio or asset.uploaded_at is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "audio not found")
    return asset


def to_prepare(project: Project) -> list[Asset]:
    """Current score and audio that passed their check but lack the editor's files (checked
    before the editor existed): validating them again makes the files."""
    current = projects_svc.current_assets(project)
    out = []
    for kind, field in ((AssetKind.score, "editor_key"), (AssetKind.audio, "peaks_key")):
        a = current.get(kind)
        if a is not None and a.checked_at and not a.check_error and not a.meta.get(field):
            out.append(a)
    return out


async def save_anchors(
    db: AsyncSession,
    storage: Storage,
    user: User,
    project_id: uuid.UUID,
    parent_version: int | None,
    items: object,
) -> AnchorSet:
    """A new manual version of the anchors, edited from `parent_version` (None: from
    scratch). Versions are never changed: an edit is always a new one."""
    project = await projects_svc.get_project(db, user, project_id)
    score, _ = _ready_assets(project)
    parent = None
    if parent_version is not None:
        parent = await _anchor_set(db, project.id, parent_version)
        if parent.score_asset_id != score.id:
            raise Conflict(
                "stale", f"as âncoras v{parent_version} são de uma partitura que já foi trocada"
            )
    score_map = await read_json(storage, score.meta["editor_key"])
    if score_map is None:
        raise Conflict("prepare", "o arquivo do editor sumiu do storage")
    anchors = check_anchors(items, score_map)
    for attempt in range(5):  # two saves at once: version numbers collide
        version = (
            await db.scalar(
                select(func.max(AnchorSet.version)).where(AnchorSet.project_id == project.id)
            )
            or 0
        ) + 1
        found = AnchorSet(
            project_id=project.id,
            version=version,
            origin=AnchorOrigin.manual,
            anchors=anchors,
            parent_id=parent.id if parent else None,
            score_asset_id=score.id,
            created_at=datetime.now(UTC),
        )
        db.add(found)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            if attempt == 4:
                raise
            continue
        break
    await db.refresh(found)
    return found
