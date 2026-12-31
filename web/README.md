# score2video web

Web app around the `score2video` core: projects, uploads, sync jobs, the anchor editor and
videos. FastAPI + SQLAlchemy 2 + Alembic + PostgreSQL, a job queue on
Redis (RQ), files in an S3-compatible storage (SeaweedFS locally), pages in Jinja2 + HTMX. It lives in
the same repo as the core and calls it as a library (`score2video.api`), never through the CLI.

Status: **W4**. You can log in, create projects, upload the score, the audio and the background
art (each file is checked by a job), run a sync and follow it live, read its report, fix the
anchors in the editor, and make the video (preview, render, play, download). Feedback, quotas,
metrics and deploy (W5) come next. The plan is in the project notes (`arquitetura-web.md`).

## Run it

With Docker, one command (from this folder; Git Bash works on Windows):

On Windows, double-click `dev.cmd` (or run `dev.cmd`, `dev.cmd smoke ...` from cmd or
PowerShell): it runs `dev.sh` with Git Bash and keeps the window open at the end, so you can
read what happened. `.gitattributes` keeps `dev.sh` with LF line endings; with CRLF bash stops at
the first line.

```sh
./dev.sh          # build, start, wait for the API, create the first user, open the browser
./dev.sh logs     # follow the API and the workers
./dev.sh stop     # stop (data stays);  ./dev.sh status;  ./dev.sh reset erases everything
./dev.sh smoke    # test everything through the API (below)
```

That starts the API, two workers (`worker-fast`, `worker-render`), PostgreSQL, Redis and the
storage (SeaweedFS, S3-compatible),
in the background. By hand it is `docker compose up -d --build`, then
`docker compose exec api python -m app.cli create-user you@example.com` the first time.

Then open http://localhost:8000. The storage answers S3 at http://localhost:9000 (another port:
`S2V_S3_PORT=9100 ./dev.sh`, or `set S2V_S3_PORT=9100` before `dev.cmd`)
(`s2v` / `s2v-dev-secret`, in `s3-dev.json`). It used to be MinIO, which stopped publishing its
images in October 2025.

Without Docker for the API (handy for debugging on Windows): start only the services, then run
uvicorn on your machine.

```sh
docker compose up -d postgres redis s3
cp .env.example .env
pip install -e .. -e ".[dev]"
alembic upgrade head
python -m app.cli create-user you@example.com
uvicorn --factory app.main:create_app --reload
python -m app.worker            # in another terminal (fast queue)
python -m app.worker render     # and another, for videos
```

On Windows the worker runs each job in its own process instead of a forked one (Windows has no
`fork`); that path has not been tried on Windows yet.

Sign-up is closed: users are created with `python -m app.cli create-user`.

## Test it end to end (smoke)

With the app running, one command goes through everything the browser does, through the API:
health, login, a new project, the uploads (straight to the storage), the file checks, the sync,
the editor's data, a preview and a video of an excerpt, downloaded at the end.

```sh
./dev.sh smoke --email you@example.com flammen.musicxml flammen.mp3 [art.png]
#   --start 30 --seconds 20   the excerpt of the video (default: the first 20 s)
#   --delete                  remove the project at the end (default: keep it, to open it)
```

With the art the video is cinematic, without it plain. The results go to `web/smoke-DATE-TIME/`
(ignored by Git): `relatorio.txt` (each step, how long it took, and where it stopped),
`previa.png`, `video.mp4` and the sync report. When a step fails, `dev.sh` also saves the
containers' logs there (`logs.txt`). `smoke.py` uses only the standard library, so it also runs
on its own against the app outside Docker (the Windows worker below):
`python smoke.py --email you@example.com --url http://localhost:8000 score.musicxml audio.mp3`.
The password is asked for, or read from `S2V_SMOKE_PASSWORD`.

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
Pillow (at most 50 megapixels). The same job leaves what the anchor editor reads (below). The
outcome lands on the asset: `checked_at`, `check_error` (a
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
## Anchor editor

`/projects/{id}/editor` (`?v=` a version of the anchors, `?t=` where to start, in seconds) shows
the score engraved by the core, with the same ids as the video, above the waveform of the
recording. Notes the sync did not hear are red, notes with an anchor blue, the note playing gold.

- Click a note, then the waveform: the anchor of that attack goes there, snapped to the nearest
  heard attack (hold Alt for no snap). Drag an anchor to move it; arrows nudge it 10 ms (Shift:
  1 ms); Delete removes it; `A` pins the selected note where the audio is; `E` marks the end.
- The notes light while the recording plays (speed 0.5×, 0.75×, 1×), through the anchors as they
  are on the page: the core's warp (piecewise-linear through the anchors) is redone in the
  browser, so an edit shows at once. An anchor can never cross its neighbours.
- The stretches to check of the sync the anchors come from are listed (in order, or the worst
  first) and shaded on the waveform; a click goes there. The sync page links each one here.
- Saving makes a new `manual` version, with the one it was edited from as `parent`; versions
  never change. The API checks the anchors with the same rules as the core's `validate_anchors`
  (a test compares them), from the score map, without Verovio.

What it reads is made when the files are checked: the score's pages and the core's `score_map`
(`projects/{id}/editor/{asset}/score.json`) and the waveform peaks of the audio, the loudest
sample of every 10 ms (`.../peaks.json`). Files checked before this existed are checked again the
first time the editor opens (`POST /api/projects/{id}/editor/prepare`). The audio is played from
the storage: `/api/projects/{id}/editor/audio/{asset}` redirects to a pre-signed URL valid for
`S2V_MEDIA_URL_TTL` (4 h); the page asks for a new one if it expires.

Plain JavaScript in `app/static/editor/` (no build, no library: the waveform is a canvas).

## Videos

`/projects/{id}/render` makes the video: the core's render options (style, layout, size, an
excerpt, the cinematic cards and credits, and the rest under "Mais opções"), a version of the
anchors (the newest by default, or the written tempo), and the project's art behind the
cinematic style. "Ver prévia" makes one frame (a job on the fast queue, a PNG); "Fazer o vídeo"
queues the render on its own queue, `render`, served by its own worker
(`python -m app.worker render`), so a video of several minutes never holds up a sync.

- The options are checked by the core (`RenderOptions.from_dict`), plus limits of the server
  (4K at most, 60 fps, 30 s cards...). `background`, `jobs` and `auto_sync` are the server's:
  the art is the project's, frame processes come from `S2V_RENDER_PROCESSES` (0: the cores, at
  most 4).
- Each video is a `render` row (number, options, anchors version, the files it was made from)
  and an MP4 in the storage under `projects/{id}/renders/`. One at a time per project.
- Progress follows the frames over SSE. Cancel is cooperative: the render looks at its job's row
  every second, stops between frames, kills ffmpeg and removes the unfinished file (killing the
  process would leave both behind). Deleting the project or the video stops it the same way.
- Played in the page from the storage (`/api/.../renders/{n}/video` redirects to a pre-signed
  URL) and downloaded as `<title> <n>.mp4`. Time limit `S2V_RENDER_TIMEOUT`, 1 h.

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
POST   /projects/{id}/anchors       save a new manual version (checked; 422 says what is wrong)
GET    /projects/{id}/editor        the editor's data (?version=); 409 `prepare`, `stale`...
POST   /projects/{id}/editor/prepare            make the editor's files of older uploads
GET    /projects/{id}/editor/files/{asset}/score|peaks   pages + score map, waveform (cached)
GET    /projects/{id}/editor/audio/{asset}      redirect to the recording in the storage
POST   /projects/{id}/previews      one frame (202, a job); GET /projects/{id}/previews/{job}
POST   /projects/{id}/renders       queue a video (202), or get the one being made (200)
GET    /projects/{id}/renders       videos, newest first;  GET /projects/{id}/renders/{n}
GET    /projects/{id}/renders/{n}/video | /download   redirect to the MP4 (inline | attachment)
DELETE /projects/{id}/renders/{n}   stops it if needed and removes the file
```

## Settings

Environment variables with the `S2V_` prefix, or a `.env` file here (see `app/config.py`).
`S2V_S3_ENDPOINT` is what the API uses; `S2V_S3_PUBLIC_ENDPOINT` is the address the browser
uses for pre-signed URLs (inside Docker the two differ: `s3:8333` and `localhost:9000`).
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
