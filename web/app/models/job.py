import enum
import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def _now() -> datetime:
    return datetime.now(UTC)


def _enum(cls) -> Enum:
    return Enum(cls, native_enum=False, length=20)


class JobKind(enum.StrEnum):
    validate = "validate"  # check an uploaded file (fast queue)
    sync = "sync"  # score + audio -> anchors and report (fast queue)
    preview = "preview"  # one frame of the video, as a PNG (fast queue)
    render = "render"  # the video (render queue: minutes, one at a time)


class JobStatus(enum.StrEnum):
    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    canceled = "canceled"


TERMINAL = frozenset({JobStatus.succeeded, JobStatus.failed, JobStatus.canceled})


class Job(Base):
    """One piece of work done by a worker. The row is the source of truth for the page;
    Redis only carries the live progress and the queue itself (the RQ job has the same id)."""

    __tablename__ = "job"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[JobKind] = mapped_column(_enum(JobKind))
    status: Mapped[JobStatus] = mapped_column(_enum(JobStatus), default=JobStatus.queued)
    stage: Mapped[str] = mapped_column(String(40), default="")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    params: Mapped[dict] = mapped_column(JSON, default=dict)  # e.g. the asset ids it works on
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    # Version of the core that ran it: a bug report can say where it happened.
    core_version: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class AnchorOrigin(enum.StrEnum):
    auto = "auto"  # made by a sync job
    manual = "manual"  # edited in the anchor editor (W3)


class AnchorSet(Base):
    """A version of the anchors of a project. Edits make a new version (parent = the one
    edited), so nothing is lost and a render can say which anchors it used."""

    __tablename__ = "anchor_set"
    __table_args__ = (UniqueConstraint("project_id", "version"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int] = mapped_column(Integer)
    origin: Mapped[AnchorOrigin] = mapped_column(_enum(AnchorOrigin))
    anchors: Mapped[list] = mapped_column(JSON)  # the core's anchors JSON (`anchors_to_json`)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("anchor_set.id", ondelete="SET NULL"), default=None
    )
    # The score the anchors point into: measures and notes only mean something there.
    score_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("asset.id", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class SyncRun(Base):
    """The outcome of a sync job: metrics for the page, the report in the storage and the
    anchors it made."""

    __tablename__ = "sync_run"
    __table_args__ = (UniqueConstraint("project_id", "number"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="CASCADE"), index=True
    )
    number: Mapped[int] = mapped_column(Integer)  # 1, 2, 3... per project, for the URLs
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("job.id", ondelete="SET NULL"), default=None
    )
    anchor_set_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("anchor_set.id", ondelete="SET NULL"), default=None
    )
    score_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("asset.id", ondelete="SET NULL"), default=None
    )
    audio_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("asset.id", ondelete="SET NULL"), default=None
    )
    method: Mapped[str] = mapped_column(String(20))  # "onsets" or "chroma"
    # Summary: everything else is in the report.
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    report_key: Mapped[str] = mapped_column(String(300))
    report_html_key: Mapped[str] = mapped_column(String(300))
    core_version: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Render(Base):
    """A video of a project: what it was made from and with which options, so it can be made
    again; the file itself once the job has finished."""

    __tablename__ = "render"
    __table_args__ = (UniqueConstraint("project_id", "number"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("project.id", ondelete="CASCADE"), index=True
    )
    number: Mapped[int] = mapped_column(Integer)  # 1, 2, 3... per project, for the URLs
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("job.id", ondelete="SET NULL"), default=None
    )
    anchor_set_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("anchor_set.id", ondelete="SET NULL"), default=None
    )
    anchor_version: Mapped[int | None] = mapped_column(Integer, default=None)  # None: as written
    score_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("asset.id", ondelete="SET NULL"), default=None
    )
    audio_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("asset.id", ondelete="SET NULL"), default=None
    )
    art_asset_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("asset.id", ondelete="SET NULL"), default=None
    )
    options: Mapped[dict] = mapped_column(JSON)  # the core's RenderOptions.to_dict()
    video_key: Mapped[str | None] = mapped_column(String(300), default=None)
    size: Mapped[int | None] = mapped_column(BigInteger, default=None)  # bytes
    duration: Mapped[float | None] = mapped_column(Float, default=None)  # seconds of video
    frames: Mapped[int | None] = mapped_column(Integer, default=None)
    scale: Mapped[int | None] = mapped_column(Integer, default=None)  # notation size used, %
    messages: Mapped[list] = mapped_column(JSON, default=list)  # the core's notes (scaled...)
    core_version: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
