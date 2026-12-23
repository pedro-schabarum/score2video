"""Uploads go browser → storage with a pre-signed form; here httpx plays the
browser and posts to the moto S3 server over real HTTP."""

import httpx
import pytest

SCORE = b'<?xml version="1.0"?><score-partwise version="4.0"></score-partwise>'


async def _project(c) -> str:
    return (await c.post("/api/projects", json={"title": "Flammen"})).json()["id"]


async def _ticket(c, pid, kind, filename, size):
    return await c.post(
        f"/api/projects/{pid}/uploads", json={"kind": kind, "filename": filename, "size": size}
    )


async def _post_to_storage(ticket: dict, data: bytes, filename: str = "f") -> httpx.Response:
    async with httpx.AsyncClient() as storage:
        return await storage.post(
            ticket["url"], data=ticket["fields"], files={"file": (filename, data)}
        )


async def _upload(c, pid, kind, filename, data: bytes) -> dict:
    r = await _ticket(c, pid, kind, filename, len(data))
    assert r.status_code == 201, r.text
    ticket = r.json()
    assert (await _post_to_storage(ticket, data, filename)).status_code in (200, 201, 204)
    r = await c.post(f"/api/projects/{pid}/assets/{ticket['asset_id']}/done")
    assert r.status_code == 200, r.text
    return r.json()


async def test_upload_score_audio_and_art(auth_client):
    c = auth_client
    pid = await _project(c)
    score = await _upload(c, pid, "score", "Flammen.musicxml", SCORE)
    assert score["status"] == "uploaded"
    assert score["size"] == len(SCORE)
    assert score["filename"] == "Flammen.musicxml"
    assert score["content_type"] == "application/vnd.recordare.musicxml+xml"
    await _upload(c, pid, "audio", "Flammen.mp3", b"ID3" + b"\0" * 1000)
    await _upload(c, pid, "art", "capa.PNG", b"\x89PNG" + b"\0" * 100)

    project = (await c.get(f"/api/projects/{pid}")).json()
    assert sorted(a["kind"] for a in project["assets"]) == ["art", "audio", "score"]
    assert all(a["status"] == "uploaded" for a in project["assets"])

    page = await c.get(f"/projects/{pid}")
    assert "Flammen.musicxml" in page.text
    listing = await c.get("/projects")
    assert "falta" not in listing.text


async def test_download_link_serves_the_file(auth_client):
    c = auth_client
    pid = await _project(c)
    asset = await _upload(c, pid, "score", "a.mxl", SCORE)
    r = await c.get(f"/api/projects/{pid}/assets/{asset['id']}/download")
    assert r.status_code == 200
    async with httpx.AsyncClient() as storage:
        got = await storage.get(r.json()["url"])
    assert got.status_code == 200
    assert got.content == SCORE
    assert 'filename="a.mxl"' in got.headers["content-disposition"]


async def test_replacing_removes_the_old_file(auth_client, app):
    c = auth_client
    pid = await _project(c)
    first = await _upload(c, pid, "score", "v1.musicxml", SCORE)
    first_key = f"projects/{pid}/score/{first['id']}.musicxml"
    assert await app.state.storage.head(first_key) is not None

    second = await _upload(c, pid, "score", "v2.mxl", SCORE + b" ")
    project = (await c.get(f"/api/projects/{pid}")).json()
    assert [a["id"] for a in project["assets"]] == [second["id"]]
    assert await app.state.storage.head(first_key) is None


async def test_done_is_idempotent(auth_client):
    c = auth_client
    pid = await _project(c)
    asset = await _upload(c, pid, "score", "a.musicxml", SCORE)
    r = await c.post(f"/api/projects/{pid}/assets/{asset['id']}/done")
    assert r.status_code == 200
    assert r.json()["id"] == asset["id"]


async def test_done_before_the_file_arrives(auth_client):
    c = auth_client
    pid = await _project(c)
    ticket = (await _ticket(c, pid, "score", "a.musicxml", 10)).json()
    r = await c.post(f"/api/projects/{pid}/assets/{ticket['asset_id']}/done")
    assert r.status_code == 409
    # A pending upload does not count as the project's score.
    project = (await c.get(f"/api/projects/{pid}")).json()
    assert [a["status"] for a in project["assets"]] == ["pending"]
    assert "falta partitura" in (await c.get("/projects")).text


@pytest.mark.parametrize(
    "kind, filename",
    [("score", "a.pdf"), ("audio", "a.musicxml"), ("art", "a.gif"), ("score", "noext")],
)
async def test_wrong_extension(auth_client, kind, filename):
    pid = await _project(auth_client)
    r = await _ticket(auth_client, pid, kind, filename, 10)
    assert r.status_code == 422


async def test_generated_kind_cannot_be_uploaded(auth_client):
    pid = await _project(auth_client)
    r = await _ticket(auth_client, pid, "reduction_mei", "a.mei", 10)
    assert r.status_code == 422


async def test_too_large_is_refused_before_upload(auth_client):
    pid = await _project(auth_client)
    r = await _ticket(auth_client, pid, "audio", "a.mp3", 2 * 1024 * 1024 + 1)
    assert r.status_code == 413


async def test_oversized_file_is_dropped_on_done(auth_client, app):
    """The storage policy limits the size; done checks it again anyway."""
    c = auth_client
    pid = await _project(c)
    ticket = (await _ticket(c, pid, "score", "a.musicxml", 10)).json()
    key = f"projects/{pid}/score/{ticket['asset_id']}.musicxml"
    big = b"x" * (1024 * 1024 + 1)
    # Bypass the pre-signed policy and put the object directly.
    app.state.storage._client.put_object(Bucket=app.state.storage.bucket, Key=key, Body=big)
    r = await c.post(f"/api/projects/{pid}/assets/{ticket['asset_id']}/done")
    assert r.status_code == 413
    assert await app.state.storage.head(key) is None
    assert (await c.get(f"/api/projects/{pid}")).json()["assets"] == []


async def test_presigned_form_is_bound_to_its_key(auth_client):
    pid = await _project(auth_client)
    ticket = (await _ticket(auth_client, pid, "score", "a.musicxml", len(SCORE))).json()
    assert ticket["fields"]["key"] == f"projects/{pid}/score/{ticket['asset_id']}.musicxml"
    assert ticket["fields"]["Content-Type"] == "application/vnd.recordare.musicxml+xml"
    assert ticket["max_size"] == 1024 * 1024


async def test_deleting_a_project_removes_its_files(auth_client, app):
    c = auth_client
    pid = await _project(c)
    asset = await _upload(c, pid, "score", "a.musicxml", SCORE)
    key = f"projects/{pid}/score/{asset['id']}.musicxml"
    assert (await c.delete(f"/api/projects/{pid}")).status_code == 204
    assert await app.state.storage.head(key) is None
