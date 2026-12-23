"""Test setup: a real database migrated with Alembic and a real S3 server (moto).

Database: S2V_TEST_DATABASE_URL (PostgreSQL in CI), or a SQLite file when unset.
Storage: moto's S3 server on a free port, a fresh bucket per test, so pre-signed
forms are posted over real HTTP exactly like the browser does."""

import os
import socket
import uuid
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from moto.server import ThreadedMotoServer
from sqlalchemy import create_engine, text

from app.cli import create_user
from app.config import Settings
from app.db import Base
from app.main import create_app

WEB = Path(__file__).resolve().parent.parent
PASSWORD = "correct horse battery"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _sync_url(url: str) -> str:
    return url.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg")


def alembic_config(url: str) -> Config:
    cfg = Config(str(WEB / "alembic.ini"))
    cfg.set_main_option("script_location", str(WEB / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["configure_logger"] = False
    return cfg


@pytest.fixture(scope="session")
def database_url(tmp_path_factory) -> str:
    url = os.environ.get("S2V_TEST_DATABASE_URL")
    if url:
        engine = create_engine(_sync_url(url))
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE"))
            conn.execute(text("CREATE SCHEMA public"))
        engine.dispose()
    else:
        url = f"sqlite+aiosqlite:///{tmp_path_factory.mktemp('db') / 'test.db'}"
    command.upgrade(alembic_config(url), "head")
    return url


@pytest.fixture(scope="session")
def s3_endpoint():
    port = _free_port()
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=port, verbose=False)
    server.start()
    yield f"http://127.0.0.1:{port}"
    server.stop()


@pytest.fixture
def settings(database_url, s3_endpoint) -> Settings:
    return Settings(
        _env_file=None,
        database_url=database_url,
        s3_endpoint=s3_endpoint,
        s3_bucket=f"test-{uuid.uuid4().hex[:12]}",
        s3_access_key="test",
        s3_secret_key="test",
        max_score_mb=1,
        max_audio_mb=2,
        max_art_mb=1,
    )


@pytest.fixture
def app(settings):
    application = create_app(settings)
    application.state.storage.ensure_bucket()
    yield application
    engine = create_engine(_sync_url(settings.database_url))
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
    engine.dispose()


@pytest.fixture
async def client(app):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    await app.state.engine.dispose()


@pytest.fixture
async def user(settings):
    return await create_user(settings.database_url, "pedro@example.com", PASSWORD, False)


async def login(client: httpx.AsyncClient, email: str, password: str = PASSWORD):
    return await client.post("/api/auth/login", data={"username": email, "password": password})


@pytest.fixture
async def auth_client(client, user):
    r = await login(client, user.email)
    assert r.status_code == 204, r.text
    return client
