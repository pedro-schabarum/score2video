"""App factory: `uvicorn --factory app.main:create_app`."""

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

import app as pkg
from app import api, pages
from app.config import DEV_SECRET, Settings, get_settings
from app.db import make_engine, make_sessionmaker
from app.queue import make_async_redis, make_redis
from app.services.storage import Storage

log = logging.getLogger("app")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if settings.secret == DEV_SECRET:
            log.warning("S2V_SECRET is the development default; set a real one outside dev")
        try:
            app.state.storage.ensure_bucket()
        except Exception as e:  # noqa: BLE001  storage down: the app still starts, /api/health says so
            log.warning("could not check bucket %s: %s", settings.s3_bucket, e)
        yield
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
