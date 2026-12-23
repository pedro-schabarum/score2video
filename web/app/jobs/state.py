"""Moving a job through its states, from inside the worker. Every change goes to the job's row
first and then to Redis, and only while the job is still live: a job canceled from the page
stays canceled whatever the worker does afterwards."""

import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

import score2video
from sqlalchemy import update

from app.jobs.runtime import Runtime
from app.models import TERMINAL, Job, JobStatus
from app.queue import publish

LIVE = (JobStatus.queued, JobStatus.running)


def snapshot(job: Job) -> dict:
    """What the page and the SSE stream show of a job."""
    return {
        "id": str(job.id),
        "kind": job.kind.value,
        "status": job.status.value,
        "stage": job.stage,
        "progress": round(job.progress, 4),
        "error": job.error,
        "result": job.result,
        "terminal": job.status in TERMINAL,
    }


def _set(rt: Runtime, job_id: uuid.UUID, **values) -> Job | None:
    """Updates a live job and publishes it; None when the job is gone or already finished."""
    with rt.sessions() as db:
        done = db.execute(
            update(Job).where(Job.id == job_id, Job.status.in_(LIVE)).values(**values)
        )
        db.commit()
        if done.rowcount == 0:
            return None
        job = db.get(Job, job_id)
    publish(rt.redis, job_id, snapshot(job))
    return job


def start(rt: Runtime, job_id: uuid.UUID) -> Job | None:
    return _set(
        rt,
        job_id,
        status=JobStatus.running,
        stage="start",
        progress=0.0,
        started_at=datetime.now(UTC),
        core_version=score2video.__version__,
    )


def succeed(rt: Runtime, job_id: uuid.UUID, result: dict) -> Job | None:
    return _set(
        rt,
        job_id,
        status=JobStatus.succeeded,
        stage="done",
        progress=1.0,
        result=result,
        finished_at=datetime.now(UTC),
    )


def fail(rt: Runtime, job_id: uuid.UUID, error: str) -> Job | None:
    return _set(
        rt, job_id, status=JobStatus.failed, error=error[:2000], finished_at=datetime.now(UTC)
    )


def cancel(rt: Runtime, job_id: uuid.UUID) -> Job | None:
    return _set(rt, job_id, status=JobStatus.canceled, finished_at=datetime.now(UTC))


class Progress:
    """`progress(stage, fraction)` for the core. The fraction is mapped into [lo, hi] of the
    whole job; Redis gets a message at most every `every` seconds (or when the stage
    changes), the database at most every `db_every`."""

    def __init__(self, rt: Runtime, job_id: uuid.UUID, every: float = 0.2, db_every: float = 1.0):
        self.rt, self.job_id = rt, job_id
        self.every, self.db_every = every, db_every
        self.stage = ""
        self.value = 0.0
        self._sent = self._saved = 0.0

    def part(self, lo: float, hi: float) -> Callable[[str, float], None]:
        return lambda stage, fraction: self(stage, lo + (hi - lo) * min(max(fraction, 0.0), 1.0))

    def __call__(self, stage: str, value: float) -> None:
        now = time.monotonic()
        changed = stage != self.stage
        self.stage, self.value = stage, max(self.value, value)
        if changed or now - self._saved >= self.db_every:
            self._saved = self._sent = now
            _set(self.rt, self.job_id, stage=stage, progress=self.value)
        elif now - self._sent >= self.every:
            self._sent = now
            publish(
                self.rt.redis,
                self.job_id,
                {
                    "id": str(self.job_id),
                    "status": JobStatus.running.value,
                    "stage": stage,
                    "progress": round(self.value, 4),
                    "terminal": False,
                },
            )
