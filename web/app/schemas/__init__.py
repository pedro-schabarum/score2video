import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models import AnchorOrigin, AssetKind, AssetStatus, JobKind, JobStatus


class ProjectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    subtitle: str = Field(default="", max_length=200)
    author: str = Field(default="", max_length=200)


class ProjectUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    subtitle: str | None = Field(default=None, max_length=200)
    author: str | None = Field(default=None, max_length=200)


class AssetRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: AssetKind
    status: AssetStatus
    filename: str
    content_type: str
    size: int | None
    meta: dict
    sha256: str | None
    checked_at: datetime | None
    check_error: str | None
    created_at: datetime
    uploaded_at: datetime | None


class ProjectRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    subtitle: str
    author: str
    created_at: datetime
    assets: list[AssetRead]


class UploadRequest(BaseModel):
    kind: AssetKind
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0)


class UploadTicket(BaseModel):
    """Post the file to `url` as multipart/form-data: every entry of `fields`
    first, then the file as `file`. Then call `.../assets/{asset_id}/done`."""

    asset_id: uuid.UUID
    url: str
    fields: dict[str, str]
    max_size: int
    expires_in: int


class DownloadLink(BaseModel):
    url: str
    expires_in: int


class JobRead(BaseModel):
    """`events` streams the job (server-sent events, `event: job`, JSON) until it ends."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    kind: JobKind
    status: JobStatus
    stage: str
    progress: float
    params: dict
    result: dict
    error: str | None
    core_version: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    events: str = ""


class SyncRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    number: int
    method: str
    metrics: dict
    job_id: uuid.UUID | None
    anchor_set_id: uuid.UUID | None
    score_asset_id: uuid.UUID | None
    audio_asset_id: uuid.UUID | None
    core_version: str
    created_at: datetime


class AnchorSetSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    version: int
    origin: AnchorOrigin
    parent_id: uuid.UUID | None
    score_asset_id: uuid.UUID | None
    created_at: datetime


class AnchorSetRead(AnchorSetSummary):
    anchors: list[dict]


class AnchorSetCreate(BaseModel):
    """A manual version of the anchors, from the editor. `anchors` is the core's JSON
    (`[{"measure": 1, "note": 1, "time": 0.5}, ..., {"end": 70.0}]`), checked on save."""

    parent_version: int | None = None  # the version it was edited from; None = from scratch
    anchors: list[dict]


class RenderRequest(BaseModel):
    """A preview or a render. `options`: the core's render options (`RenderOptions`, one per
    flag of `score2video render`), as JSON; `background`, `jobs` and `auto_sync` are the
    server's."""

    options: dict = {}
    use_anchors: bool = True  # False: the tempo written in the score
    anchor_version: int | None = None  # None: the newest for the current score
    use_art: bool = True  # the project's art behind the cinematic style
    at: float | None = None  # previews: the second of the recording shown


class RenderRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    number: int
    job_id: uuid.UUID | None
    anchor_version: int | None
    options: dict
    size: int | None
    duration: float | None
    frames: int | None
    scale: int | None
    messages: list
    core_version: str
    created_at: datetime
    finished_at: datetime | None
    ready: bool = False  # the video is in the storage
    job: "JobRead | None" = None
