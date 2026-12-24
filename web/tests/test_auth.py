import score2video
from sqlalchemy import create_engine, func, select

from app.auth import COOKIE_NAME
from app.cli import main as cli_main
from app.models import AccessToken
from tests.conftest import PASSWORD, _sync_url, login


async def test_health(client):
    r = await client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["database"] and body["storage"]
    assert body["core_version"] == score2video.__version__


async def test_login_sets_cookie_and_me_works(client, user):
    r = await login(client, user.email)
    assert r.status_code == 204
    assert COOKIE_NAME in r.cookies
    me = await client.get("/api/users/me")
    assert me.status_code == 200
    assert me.json()["email"] == user.email


async def test_wrong_password_is_refused(client, user):
    r = await login(client, user.email, "wrong password")
    assert r.status_code == 400
    assert (await client.get("/api/users/me")).status_code == 401


async def test_signup_is_closed(client):
    r = await client.post(
        "/api/auth/register", json={"email": "x@example.com", "password": "12345678"}
    )
    assert r.status_code in (404, 405)


async def test_logout_revokes_the_session(client, user, settings):
    await login(client, user.email)
    token = client.cookies[COOKIE_NAME]
    r = await client.post("/api/auth/logout")
    assert r.status_code == 204
    # The token row is gone, so the old cookie no longer works.
    client.cookies.set(COOKIE_NAME, token)
    assert (await client.get("/api/users/me")).status_code == 401
    engine = create_engine(_sync_url(settings.database_url))
    with engine.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(AccessToken)) == 0
    engine.dispose()


async def test_api_needs_login(client):
    assert (await client.get("/api/projects")).status_code == 401
    assert (await client.post("/api/projects", json={"title": "x"})).status_code == 401


async def test_pages_redirect_to_login(client):
    for path in ("/", "/projects"):
        r = await client.get(path)
        assert r.status_code == 303
        assert r.headers["location"] == "/login"
    assert (await client.get("/login")).status_code == 200


async def test_login_page_flow(client, user):
    r = await client.post("/login", data={"username": user.email, "password": "nope"})
    assert r.status_code == 400
    assert "incorretos" in r.text

    r = await client.post("/login", data={"username": user.email, "password": PASSWORD})
    assert r.status_code == 303
    assert r.headers["location"] == "/projects"
    page = await client.get("/projects")
    assert page.status_code == 200
    assert user.email in page.text

    r = await client.post("/logout")
    assert r.status_code == 303
    assert (await client.get("/projects")).status_code == 303


def test_cli_create_user(settings, monkeypatch, capsys):
    monkeypatch.setenv("S2V_DATABASE_URL", settings.database_url)
    monkeypatch.setenv("S2V_NEW_PASSWORD", "a long password")
    from app.config import get_settings

    get_settings.cache_clear()
    try:
        assert cli_main(["has-users"]) == 1  # none yet
        assert cli_main(["create-user", "cli@example.com"]) == 0
        assert cli_main(["has-users"]) == 0
        assert "cli@example.com" in capsys.readouterr().out
        assert cli_main(["create-user", "cli@example.com"]) == 1
        monkeypatch.setenv("S2V_NEW_PASSWORD", "short")
        assert cli_main(["create-user", "other@example.com"]) == 2
    finally:
        get_settings.cache_clear()
