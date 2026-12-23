"""Redis: the RQ queue and the live progress of each job.

The worker writes the state of a job to its row in the database (the source of truth) and
publishes the same snapshot on `s2v:job:{id}`; the SSE endpoint forwards those messages. A
message that nobody hears is not lost: the endpoint starts from the row."""

import json
import uuid

import redis
import redis.asyncio as aredis

FAST = "fast"  # validation, sync, previews: seconds
RENDER = "render"  # videos: minutes; one worker, so renders do not fight over the CPU


def channel(job_id: uuid.UUID | str) -> str:
    return f"s2v:job:{job_id}"


def make_redis(url: str) -> redis.Redis:
    """Synchronous client, for RQ (it wants bytes, so no decode_responses)."""
    return redis.Redis.from_url(url)


def make_async_redis(url: str) -> aredis.Redis:
    return aredis.Redis.from_url(url, decode_responses=True)


def publish(conn: redis.Redis, job_id: uuid.UUID | str, snapshot: dict) -> None:
    conn.publish(channel(job_id), json.dumps(snapshot))
