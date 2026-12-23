# score2video web

Web app around the `score2video` core: projects, uploads, sync jobs, and (in the next steps)
anchor editing and render jobs. FastAPI + SQLAlchemy 2 + Alembic + PostgreSQL, a job queue on
Redis (RQ), files in an S3-compatible storage (MinIO locally), pages in Jinja2 + HTMX. It lives in
the same repo as the core and calls it as a library (`score2video.api`), never through the CLI.

Status: **W2**. You can log in, create projects, upload the score, the audio and the background
art (each file is checked by a job), run a sync and follow it live, and read its report. The
anchor editor (W3) and the render (W4) come next. The plan is in the project notes
(`arquitetura-web.md`).

## Run it

With Docker (from this folder):

```sh
docker compose up --build
docker compose exec api python -m app.cli create-user you@example.com
```

That starts the API, one worker (`worker-fast`), PostgreSQL, Redis and MinIO.

Then open http://localhost:8000. The MinIO console is at http://localhost:9001
(`minioadmin` / `minioadmin`).

Without Docker for the API (handy for debugging on Windows): start only the services, then run
uvicorn on your machine.

```sh
docker compose up -d postgres redis minio
cp .env.example .env
pip install -e .. -e ".[dev]"
alembic upgrade head
python -m app.cli create-user you@example.com
uvicorn --factory app.main:create_app --reload
python -m app.worker            # in another terminal
```

On Windows the worker runs each job in its own process instead of a forked one (Windows has no
`fork`); that path has not been tried on Windows yet.

Sign-up is closed: users are created with `python -m app.cli create-user`.

## How an upload works

Big files never pass through the API.

1. `POST /api/projects/{id}/uploads` with `{kind, filename, size}` returns a pre-signed form
   (`url`, `fields`, `max_size`). The API picks the content type from the extension and the
   storage refuses files bigger than the limit for that kind.
2. The browser posts the file straight to the storage (`fields` first, then `file`).
3. `POST /api/projects/{id}/assets/{asset_id}/done` checks that the object is there and its size,
   marks the asset as uploaded and removes the previous file of the same kind.

Each upload gets its own key, `projects/{project}/{kind}/{asset}{ext}`, so a replacement never
overwrites a file that is still in use.

Limits (MB, `S2V_MAX_*_MB`): score 20, audio 200, art 20.

Once confirmed, each file is checked by a job (see below): the score is read with `defusedxml`
first (no entity declarations or external references, which Verovio would follow) and then with
the core's `info`; the audio with `ffprobe` (at most `S2V_MAX_AUDIO_MINUTES`, 20); the art with
Pillow (at most 50 megapixels). The outcome lands on the asset: `checked_at`, `check_error` (a
message for the person) and `meta` (measures and duration; codec and duration; image size), plus
its `sha256`.

## Jobs

Nothing heavy runs inside a request. `POST /api/projects/{id}/sync` creates a row in `job`,
queues it on Redis (RQ, queue `fast`) and returns `202`. A worker (`python -m app.worker`) picks
it up, in a forked process per job, and:

1. downloads the score and the audio from the storage to a temporary folder;
2. engraves the score and calls `score2video.api.sync`, reporting progress;
3. stores the report (`report_data` as JSON, and the HTML page) under
   `projects/{id}/syncs/{run}/`, a new version of the anchors (`anchor_set`, origin `auto`) and a
   `sync_run` with the numbers the page shows (method, attacks heard, first note, largest drift,
   stretches to check).

The job's row is the source of truth: `status` (`queued`, `running`, `succeeded`, `failed`,
`canceled`), `stage`, `progress` (0 to 1), `error`, `result` and the core's version. The worker
writes it and publishes the same snapshot on Redis (`s2v:job:{id}`);
`GET /api/jobs/{id}/events` streams it as server-sent events, starting from the row and
rereading it after 15 s of silence, so a worker that died without a word still ends the stream.
The project page follows jobs with HTMX's SSE extension (`/projects/{id}/jobs/{job}/events`
sends HTML fragments).

- One sync per project at a time: asking again while one is queued or running returns it.
- Cancel (`POST /api/jobs/{id}/cancel`) takes a queued job out of the queue or kills the process
  running it; the row says `canceled` and the worker never writes over that.
- Time limits (`S2V_VALIDATE_TIMEOUT` 60 s, `S2V_SYNC_TIMEOUT` 300 s): past them the job fails
  with "passou do tempo limite". Failures caused by the file say what is wrong with it.
- Jobs must run on the main thread of their process: Verovio cannot load its fonts from any other
  thread. The worker does that; never call the core from a thread pool.
## API

All under `/api`, JSON, authenticated by the session cookie (`/docs` has the full schema).

```
POST   /auth/login  /auth/logout   form login (username = e-mail), cookie session
GET    /users/me
GET    /health                      database, storage, core and web versions
GET    /projects   POST /projects
GET    /projects/{id}   PATCH   DELETE (also deletes its files)
POST   /projects/{id}/uploads
POST   /projects/{id}/assets/{asset}/done
GET    /projects/{id}/assets/{asset}/download   short-lived pre-signed link
POST   /projects/{id}/sync          queue a sync (202), or get the one already running (200)
GET    /projects/{id}/jobs          latest jobs (sync and file checks)
GET    /jobs/{id}                   one job;  POST /jobs/{id}/cancel
GET    /jobs/{id}/events            server-sent events (`event: job`, JSON) until it ends
GET    /projects/{id}/syncs         sync runs, newest first;  GET /projects/{id}/syncs/{n}
GET    /projects/{id}/syncs/{n}/report          the core's report data (JSON)
GET    /projects/{id}/anchors       anchor versions;  GET /projects/{id}/anchors/{v}
GET    /projects/{id}/anchors/{v}/download      as the .anchors.json the CLI reads
```

## Settings

Environment variables with the `S2V_` prefix, or a `.env` file here (see `app/config.py`).
`S2V_S3_ENDPOINT` is what the API uses; `S2V_S3_PUBLIC_ENDPOINT` is the address the browser
uses for pre-signed URLs (inside Docker the two differ: `minio:9000` and `localhost:9000`).
With a hosted storage (R2, B2), the bucket needs a CORS rule that allows `POST` from the app.

## Tests

```sh
pytest -q                     # SQLite + an in-process S3 server (moto) + fakeredis
S2V_TEST_DATABASE_URL=postgresql+psycopg://user:pass@localhost:5432/s2v_test \
S2V_TEST_REDIS_URL=redis://localhost:6379/1 pytest -q
```

Jobs run inside the test process through RQ (`run_jobs`), against the same database and storage;
the sync tests use an MP3 synthesized from `examples/scale.musicxml` at a known tempo, so the
result can be checked note by note.

The tests run the Alembic migrations (and check that they match the models) and post the
uploads over real HTTP to the S3 server, like the browser does. moto does not enforce the size
limit of the pre-signed form, so that limit is checked again on `done` (and tested there). CI
(`.github/workflows/web.yml`) runs them on PostgreSQL and Redis and builds the Docker image.
