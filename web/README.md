# score2video web

Web app around the `score2video` core: projects, uploads, and (in the next steps) sync,
anchor editing and render jobs. FastAPI + SQLAlchemy 2 + Alembic + PostgreSQL, files in an
S3-compatible storage (MinIO locally), pages in Jinja2. It lives in the same repo as the core and
calls it as a library (`score2video.api`), never through the CLI.

Status: **W1** (skeleton). You can log in, create projects and upload the score, the audio and
the background art. Jobs (`info`, `sync`, render) start in W2. The plan is in the project notes
(`arquitetura-web.md`).

## Run it

With Docker (from this folder):

```sh
docker compose up --build
docker compose exec api python -m app.cli create-user you@example.com
```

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
```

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
```

## Settings

Environment variables with the `S2V_` prefix, or a `.env` file here (see `app/config.py`).
`S2V_S3_ENDPOINT` is what the API uses; `S2V_S3_PUBLIC_ENDPOINT` is the address the browser
uses for pre-signed URLs (inside Docker the two differ: `minio:9000` and `localhost:9000`).
With a hosted storage (R2, B2), the bucket needs a CORS rule that allows `POST` from the app.

## Tests

```sh
pytest -q                     # SQLite + an in-process S3 server (moto)
S2V_TEST_DATABASE_URL=postgresql+psycopg://user:pass@localhost:5432/s2v_test pytest -q
```

The tests run the Alembic migrations (and check that they match the models) and post the
uploads over real HTTP to the S3 server, like the browser does. moto does not enforce the size
limit of the pre-signed form, so that limit is checked again on `done` (and tested there). CI
(`.github/workflows/web.yml`) runs them on PostgreSQL and builds the Docker image.
