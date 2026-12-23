from app.cli import create_user
from tests.conftest import PASSWORD, login


async def test_create_list_get_update_delete(auth_client):
    c = auth_client
    r = await c.post("/api/projects", json={"title": "Flammen", "author": "Pedro"})
    assert r.status_code == 201
    project = r.json()
    assert project["title"] == "Flammen"
    assert project["subtitle"] == ""
    assert project["assets"] == []
    pid = project["id"]

    listed = (await c.get("/api/projects")).json()
    assert [p["id"] for p in listed] == [pid]

    r = await c.patch(f"/api/projects/{pid}", json={"subtitle": "para piano"})
    assert r.status_code == 200
    assert r.json()["subtitle"] == "para piano"
    assert r.json()["title"] == "Flammen"

    assert (await c.delete(f"/api/projects/{pid}")).status_code == 204
    assert (await c.get(f"/api/projects/{pid}")).status_code == 404
    assert (await c.get("/api/projects")).json() == []


async def test_title_is_required(auth_client):
    r = await auth_client.post("/api/projects", json={"title": ""})
    assert r.status_code == 422


async def test_someone_elses_project_is_not_found(auth_client, settings, app):
    pid = (await auth_client.post("/api/projects", json={"title": "minha"})).json()["id"]

    await create_user(settings.database_url, "outro@example.com", PASSWORD, False)
    await auth_client.post("/api/auth/logout")
    assert (await login(auth_client, "outro@example.com")).status_code == 204

    assert (await auth_client.get("/api/projects")).json() == []
    assert (await auth_client.get(f"/api/projects/{pid}")).status_code == 404
    assert (await auth_client.patch(f"/api/projects/{pid}", json={"title": "x"})).status_code == 404
    assert (await auth_client.delete(f"/api/projects/{pid}")).status_code == 404
    r = await auth_client.post(
        f"/api/projects/{pid}/uploads", json={"kind": "score", "filename": "a.mxl", "size": 10}
    )
    assert r.status_code == 404
    assert (await auth_client.get(f"/projects/{pid}")).status_code == 404


async def test_project_pages(auth_client):
    r = await auth_client.post(
        "/projects/new", data={"title": "Yule", "subtitle": "", "author": "Pedro"}
    )
    assert r.status_code == 303
    location = r.headers["location"]
    page = await auth_client.get(location)
    assert page.status_code == 200
    assert "Yule" in page.text
    assert page.text.count('class="card upload"') == 3

    listing = await auth_client.get("/projects")
    assert "Yule" in listing.text
    assert "falta partitura" in listing.text
