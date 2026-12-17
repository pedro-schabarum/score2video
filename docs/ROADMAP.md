# Roadmap

## Phase 1: CLI (done, v0.1)

`score2video render` and `info`; offset, fit and anchor-based sync; light/dark themes; tests.

## Phase 2: job service (queue + workers)

Goal: rendering a video takes tens of seconds to minutes, so it should not run inside an HTTP request.
The point of this phase is the backend plumbing around the existing core, not new music features.

- **API** (FastAPI): `POST /jobs` (multipart: score, audio, options) returns `202` with a job id;
  `GET /jobs/{id}` returns status and progress; `GET /jobs/{id}/video` streams the result;
  `DELETE /jobs/{id}`.
- **Job states**: `queued → running → done | failed | cancelled`, with `progress` (0 to 1),
  timestamps and an error message.
- **Queue and workers**: start with a Postgres table claimed with `SELECT ... FOR UPDATE SKIP LOCKED`
  (one fewer moving part than Redis); keep the queue behind an interface so RQ/Redis can replace it.
  The worker calls the same `render` function the CLI uses, reporting progress through a callback.
- **Storage**: a `Storage` interface with a local-disk implementation first, then S3-compatible
  (MinIO in docker-compose). Uploads and results get an expiry and a cleanup job.
- **Robustness**: file size and duration limits, per-job timeout, retries only for infrastructure
  failures (not for bad scores), idempotency key on `POST /jobs`, worker heartbeat so crashed jobs
  return to the queue.
- **Ops**: `docker-compose.yml` (api, worker, postgres, minio), structured logs with the job id,
  `/healthz`, Prometheus metrics (queue depth, render time per minute of music).
- **Tests**: API tests with a test database; one end-to-end test that submits a job and downloads
  the video.

## Phase 3: assisted synchronisation (classical signal processing, no ML)

**Done (v0.2):** `score2video sync` and `render --auto-sync` (onsets by spectral flux, Viterbi with
smooth tempo, anchors simplified by Douglas-Peucker). Still open: test on recordings of human
performances, tune the detector for pedal and noise, and the items below.

- Suggest anchors automatically by matching each score attack to a detected audio onset, with the
  tempo allowed to change only smoothly (dynamic programming over the sequence of attacks), and the
  final chord anchored on the strongest onset before the sound decays. Output an `anchors.json` the
  user can correct by hand. Chroma-based DTW alone is not accurate enough inside a ritardando: on a
  real piece it missed measure starts by 0.2 to 0.5 s.
- A simple web page to drag anchors over a waveform.

## Phase 4: scores and polish

- Multi-staff and orchestral scores: highlight per staff, system-by-system scrolling.
- Scrolling (horizontal) layout as an alternative to paged layout. `--auto-layout` already keeps
  pages from flipping too fast, but for very fast or very long pieces a continuous scroll has no
  page turns at all.
- Cinematic style is done (crossfade, title text, fades); opening card done (`--intro`); still open: an outro card with credits (the faster renderer is done: OpenCV plus
  `--jobs`).
- Fixture scores covering chords, tuplets, repeats, grand staff and pickup measures.

## Phase 5: deploy and measure

- Deploy the compose stack on a small VM, add a load test (k6 or locust) and record throughput:
  seconds of video rendered per CPU-second, and how the queue behaves under load.
