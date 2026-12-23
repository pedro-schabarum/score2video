"""What a job needs inside the worker process: settings, database, storage and Redis.

Built lazily, once per process: RQ forks a process per job, and the failure callbacks run in
the parent, so the cache is keyed by pid and a connection is never shared across a fork.
Tests replace it with `set_runtime`."""

import os
from dataclasses import dataclass

import redis
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.db import make_sync_sessionmaker
from app.queue import make_redis
from app.services.storage import Storage


@dataclass
class Runtime:
    settings: Settings
    sessions: sessionmaker[Session]
    storage: Storage
    redis: redis.Redis

    @classmethod
    def from_settings(cls, settings: Settings) -> "Runtime":
        _, sessions = make_sync_sessionmaker(settings.database_url)
        return cls(settings, sessions, Storage(settings), make_redis(settings.redis_url))


_runtime: tuple[int, Runtime] | None = None
_fixed: Runtime | None = None


def get_runtime() -> Runtime:
    global _runtime
    if _fixed is not None:
        return _fixed
    if _runtime is None or _runtime[0] != os.getpid():
        _runtime = (os.getpid(), Runtime.from_settings(get_settings()))
    return _runtime[1]


def set_runtime(runtime: Runtime | None) -> None:
    """Use this runtime in every process (tests run the jobs in their own process)."""
    global _fixed
    _fixed = runtime
