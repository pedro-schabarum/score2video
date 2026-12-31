"""App factory: `uvicorn --factory app.main:create_app`."""

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

import app as pkg
from app import api, pages
from app.config import DEV_SECRET, Settings, get_settings
from app.db import make_engine, make_sessionmaker
from app.queue import make_async_redis, make_redis
from app.services.storage import Storage

log = logging.getLogger("app")

BUCKET_RETRY_SECONDS = 2.0
BUCKET_TRIES = 60  # two minutes


async def _ensure_bucket(storage: Storage, bucket: str) -> bool:
    for attempt in range(1, BUCKET_TRIES + 1):
        try:
            await run_in_threadpool(storage.ensure_bucket)
            return True
        except Exception as e:  # noqa: BLE001  storage not up yet: try again
            if attempt in (1, BUCKET_TRIES):
                log.warning("could not check bucket %s (try %d): %s", bucket, attempt, e)
            await asyncio.sleep(BUCKET_RETRY_SECONDS)
    log.error("gave up on bucket %s; restart the API once the storage is up", bucket)
    return False


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings.secret == DEV_SECRET:
            log.warning("S2V_SECRET is the development default; set a real one outside dev")
        # The storage may still be starting (outside Docker nothing waits for it): keep trying in
        # the background. Meanwhile the app runs and /api/health says the storage is down.
        bucket_task = asyncio.create_task(_ensure_bucket(app.state.storage, settings.s3_bucket))
        yield
        bucket_task.cancel()
        await app.state.aredis.aclose()
        app.state.redis.close()
        await app.state.engine.dispose()

    app = FastAPI(title="score2video", version=pkg.__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = make_engine(settings.database_url)
    app.state.sessionmaker = make_sessionmaker(app.state.engine)
    app.state.storage = Storage(settings)
    app.state.redis = make_redis(settings.redis_url)  # RQ (sync)
    app.state.aredis = make_async_redis(settings.redis_url)  # job events (SSE)

    static = Path(__file__).resolve().parent / "static"
    app.mount("/static", StaticFiles(directory=static), name="static")
    app.include_router(api.router)
    app.include_router(pages.router)
    return app
