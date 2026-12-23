"""Anchor editor (W3): the files the validation leaves for it, its data, the audio, and saving
manual versions of the anchors."""
# ruff: noqa: F811  (the `recording` fixture is imported from test_jobs)

import random
import uuid

import httpx
import pytest
from score2video import api as core

from app.jobs.runtime import get_runtime
from app.models import Asset
from app.services.editor import check_anchors
from tests.conftest import PASSWORD, login, run_jobs
from tests.test_jobs import EXAMPLE, LEAD, _ready, _upload, recording  # noqa: F401  (fixture)


async def _synced(c, app, recording) -> str:
    pid = await _ready(c, app, recording)
    await c.post(f"/api/projects/{pid}/sync")
    assert run_jobs(app) == 1
    return pid


def _meta(app, pid, kind) -> dict:
    with get_runtime().sessions() as db:
        a = db.query(Asset).filter_by(project_id=uuid.UUID(pid), kind=kind).one()
        return dict(a.meta)


async def test_validation_leaves_the_editor_files(auth_client, app, recording):
    c = auth_client
    pid = await _ready(c, app, recording)
    score_meta, audio_meta = _meta(app, pid, "score"), _meta(app, pid, "audio")
    assert score_meta["measures"] == 16 and score_meta["editor_key"].endswith("/score.json")
    assert audio_meta["peaks_key"].endswith("/peaks.json")

    data = (await c.get(f"/api/projects/{pid}/editor")).json()
    assert data["anchor_set"] is None and data["sync"] is None  # nothing synced yet
    assert data["latest_version"] is None

    r = await c.get(data["score"]["url"])
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"]
    m = r.json()
    score = core.load_score(EXAMPLE)
    assert m["pages"] == score.pages  # same engraving, same ids as the video
    assert m["attacks"] == core.score_map(score)["attacks"]

    p = (await c.get(data["audio"]["peaks_url"])).json()
    assert p["rate"] == 100 and max(p["peaks"]) == 255
    assert len(p["peaks"]) == pytest.approx(data["audio"]["duration"] * 100, abs=20)  # MP3 padding
    first = next(i for i, v in enumerate(p["peaks"]) if v > 40)  # silence, then the 1st note
    assert first / 100 == pytest.approx(LEAD, abs=0.05)


async def test_editor_data_after_a_sync(auth_client, app, recording):
    c = auth_client
    pid = await _synced(c, app, recording)
    data = (await c.get(f"/api/projects/{pid}/editor")).json()
    a = data["anchor_set"]
    assert a["version"] == 1 and a["origin"] == "auto" and a["parent_version"] is None
    report = (await c.get(f"/api/projects/{pid}/syncs/1/report")).json()
    assert a["anchors"] == (await c.get(f"/api/projects/{pid}/anchors/1")).json()["anchors"]
    s = data["sync"]
    assert s["number"] == 1 and s["onsets"] == report["onsets"]
    assert s["stretches"] == report["stretches"]
    assert len(s["unheard"]) == sum(not x["heard"] for x in report["attacks"])


async def test_save_makes_a_new_manual_version(auth_client, app, recording):
    c = auth_client
    pid = await _synced(c, app, recording)
    auto = (await c.get(f"/api/projects/{pid}/anchors/1")).json()["anchors"]
    edited = [dict(x) for x in auto]
    edited[1]["time"] = round((edited[0]["time"] + edited[1]["time"]) / 2, 3)
    random.Random(3).shuffle(edited)  # any order: saved sorted by score time
    r = await c.post(f"/api/projects/{pid}/anchors", json={"parent_version": 1, "anchors": edited})
    assert r.status_code == 201, r.text
    saved = r.json()
    assert saved["version"] == 2 and saved["origin"] == "manual"
    assert saved["anchors"][1]["time"] == edited[[e["time"] for e in edited].index(
        saved["anchors"][1]["time"])]["time"]  # fmt: skip
    assert [x.get("measure") for x in saved["anchors"]] == [x.get("measure") for x in auto]
    assert core.anchors_from_json(saved["anchors"])  # the command line reads it

    data = (await c.get(f"/api/projects/{pid}/editor?version=2")).json()
    assert data["anchor_set"]["parent_version"] == 1 and data["latest_version"] == 2
    assert data["sync"]["number"] == 1  # still the report of the sync it came from
    newest = (await c.get(f"/api/projects/{pid}/editor")).json()
    assert newest["anchor_set"]["version"] == 2

    # From scratch: no parent, no report.
    r = await c.post(
        f"/api/projects/{pid}/anchors",
        json={"anchors": [{"measure": 1, "time": 0.5}, {"end": 40.0}]},
    )
    assert r.status_code == 201 and r.json()["parent_id"] is None
    assert (await c.get(f"/api/projects/{pid}/editor?version=3")).json()["sync"] is None
    page = await c.get(f"/projects/{pid}")
    assert "/editor?v=3" in page.text and "manual (de v1)" in page.text


@pytest.mark.parametrize(
    ("anchors", "message"),
    [
        ([], "nenhuma âncora"),
        ([{"measure": 1, "time": 2.0}, {"measure": 2, "time": 1.0}], "precisa vir depois"),
        ([{"measure": 99, "time": 1.0}], "o c. 99 não existe"),
        ([{"measure": 1, "note": 9, "time": 1.0}], "não há o 9º"),
        ([{"measure": 1, "time": 1.0}, {"measure": 1, "note": 1, "time": 2.0}], "mesmo ponto"),
        ([{"measure": 1, "time": -1.0}], "mal escrita"),
        ([{"time": 1.0}], "mal escrita"),
        (["x"], "valid dictionary"),  # pydantic, before the check
    ],
)
async def test_bad_anchors_are_refused_with_a_reason(auth_client, app, recording, anchors, message):
    c = auth_client
    pid = await _synced(c, app, recording)
    r = await c.post(f"/api/projects/{pid}/anchors", json={"parent_version": 1, "anchors": anchors})
    assert r.status_code == 422, r.text
    assert message in str(r.json()["detail"])
    assert len((await c.get(f"/api/projects/{pid}/anchors")).json()) == 1


async def test_a_nan_time_is_refused(auth_client, app, recording):
    c = auth_client
    pid = await _synced(c, app, recording)
    body = '{"anchors": [{"measure": 1, "time": NaN}]}'
    r = await c.post(
        f"/api/projects/{pid}/anchors", content=body, headers={"content-type": "application/json"}
    )
    assert r.status_code == 422


def test_check_agrees_with_the_core():
    score = core.load_score(EXAMPLE)
    m = core.score_map(score)
    rng = random.Random(7)
    agreed = 0
    for _ in range(300):
        items = []
        for _ in range(rng.randint(1, 5)):
            if rng.random() < 0.15:
                items.append({"end": round(rng.uniform(0, 40), 3)})
            else:
                items.append(
                    {
                        "measure": rng.randint(1, 17),
                        "note": rng.randint(1, 5),
                        "time": round(rng.uniform(0, 40), 3),
                    }
                )
        try:
            core.validate_anchors(score, core.anchors_from_json(items))
            core_ok = True
        except ValueError:
            core_ok = False
        try:
            check_anchors(items, m)
            web_ok = True
        except Exception:  # noqa: BLE001  the 422
            web_ok = False
        assert core_ok == web_ok, items
        agreed += core_ok
    assert 10 < agreed < 290  # both kinds were tried


async def test_anchors_of_a_replaced_score_are_stale(auth_client, app, recording):
    c = auth_client
    pid = await _synced(c, app, recording)
    old_key = _meta(app, pid, "score")["editor_key"]
    await _upload(c, pid, "score", "scale2.musicxml", EXAMPLE.read_bytes())
    run_jobs(app)
    r = await c.get(f"/api/projects/{pid}/editor?version=1")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "stale"
    r = await c.post(
        f"/api/projects/{pid}/anchors",
        json={"parent_version": 1, "anchors": [{"measure": 1, "time": 0.5}]},
    )
    assert r.status_code == 409
    storage = app.state.storage
    assert await storage.read(old_key) is None  # went with the old score
    # From scratch on the new score is fine.
    r = await c.post(
        f"/api/projects/{pid}/anchors", json={"anchors": [{"measure": 1, "time": 0.5}]}
    )
    assert r.status_code == 201


async def test_older_files_are_prepared_on_demand(auth_client, app, recording):
    c = auth_client
    pid = await _ready(c, app, recording)
    with get_runtime().sessions() as db:  # as if checked before the editor existed
        for a in db.query(Asset).filter_by(project_id=uuid.UUID(pid)):
            a.meta = {k: v for k, v in a.meta.items() if k not in ("editor_key", "peaks_key")}
        db.commit()
    r = await c.get(f"/api/projects/{pid}/editor")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "prepare"
    jobs = (await c.post(f"/api/projects/{pid}/editor/prepare")).json()
    assert sorted(j["kind"] for j in jobs) == ["validate", "validate"]
    again = (await c.post(f"/api/projects/{pid}/editor/prepare")).json()
    assert {j["id"] for j in again} == {j["id"] for j in jobs}  # not queued twice
    assert run_jobs(app) == 2
    assert (await c.get(f"/api/projects/{pid}/editor")).status_code == 200
    assert (await c.post(f"/api/projects/{pid}/editor/prepare")).json() == []


async def test_audio_redirects_to_the_storage(auth_client, app, recording):
    c = auth_client
    pid = await _ready(c, app, recording)
    data = (await c.get(f"/api/projects/{pid}/editor")).json()
    r = await c.get(data["audio"]["src"])
    assert r.status_code == 307 and r.headers["cache-control"] == "no-store"
    async with httpx.AsyncClient() as storage:
        part = await storage.get(r.headers["location"], headers={"Range": "bytes=0-99"})
    assert part.status_code == 206 and part.content == recording[:100]
    assert (await c.get(f"/api/projects/{pid}/editor/audio/{uuid.uuid4()}")).status_code == 404


async def test_editor_page(auth_client, app, recording, client):
    c = auth_client
    pid = await _synced(c, app, recording)
    r = await c.get(f"/projects/{pid}/editor?v=1&t=3.5")
    assert r.status_code == 200
    assert f'data-project="{pid}"' in r.text and 'data-version="1"' in r.text
    assert 'data-start="3.5"' in r.text and "editor/editor.js" in r.text
    assert (await c.get("/static/editor/editor.js")).status_code == 200
    assert f"/projects/{pid}/editor?v=1" in (await c.get(f"/projects/{pid}/syncs/1")).text
    await c.post("/api/auth/logout")
    assert (await c.get(f"/projects/{pid}/editor")).status_code == 303


async def test_other_peoples_editor_is_404(auth_client, app, recording, settings):
    from app.cli import create_user

    c = auth_client
    pid = await _synced(c, app, recording)
    data = (await c.get(f"/api/projects/{pid}/editor")).json()
    await create_user(settings.database_url, "outra@example.com", PASSWORD, False)
    await c.post("/api/auth/logout")
    assert (await login(c, "outra@example.com")).status_code == 204
    for path in (
        f"/api/projects/{pid}/editor",
        data["score"]["url"],
        data["audio"]["peaks_url"],
        data["audio"]["src"],
        f"/projects/{pid}/editor",
    ):
        assert (await c.get(path)).status_code == 404, path
    r = await c.post(f"/api/projects/{pid}/anchors", json={"anchors": [{"measure": 1, "time": 1}]})
    assert r.status_code == 404
    assert (await c.post(f"/api/projects/{pid}/editor/prepare")).status_code == 404
