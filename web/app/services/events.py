"""Server-sent events for one job. The stream starts from the job's row, then forwards what
the worker publishes on Redis; every `keepalive` seconds of silence it reads the row again, so
a worker that died without a word (or a missed message) still ends the stream. It closes once
the job is finished."""

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator, Callable

from fastapi import FastAPI

from app.jobs.state import snapshot
from app.models import Job
from app.queue import channel


def sse(event: str, data: str) -> str:
    lines = "".join(f"data: {line}\n" for line in data.splitlines() or [""])
    return f"event: {event}\n{lines}\n"


async def _load(app: FastAPI, job_id: uuid.UUID) -> dict | None:
    async with app.state.sessionmaker() as db:
        job = await db.get(Job, job_id)
        return snapshot(job) if job else None


async def job_stream(
    app: FastAPI, job_id: uuid.UUID, fmt: Callable[[dict], str]
) -> AsyncIterator[str]:
    keepalive = app.state.settings.sse_keepalive
    pubsub = app.state.aredis.pubsub()
    await pubsub.subscribe(channel(job_id))
    try:
        # Subscribed first, read the row second: nothing can fall in between.
        current = await _load(app, job_id)
        if current is None:
            return
        yield fmt(current)
        quiet_since = time.monotonic()
        while not current["terminal"]:
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if msg is None:
                await asyncio.sleep(0.05)
                if time.monotonic() - quiet_since < keepalive:
                    continue
                quiet_since = time.monotonic()
                fresh = await _load(app, job_id)
                if fresh is None:
                    return
                if fresh == current:
                    yield ": keepalive\n\n"
                    continue
                current = fresh
            else:
                quiet_since = time.monotonic()
                current = {**current, **json.loads(msg["data"])}
            yield fmt(current)
    finally:
        await pubsub.unsubscribe()
        await pubsub.aclose()


def json_event(state: dict) -> str:
    return sse("job", json.dumps(state))
