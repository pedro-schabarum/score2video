import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models import AssetKind, AssetStatus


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
