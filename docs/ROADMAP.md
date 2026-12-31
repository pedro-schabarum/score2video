# Roadmap

## Done

- **v0.1** — `score2video info` and `render`: Verovio engraving on pages that map 1:1 to video
  pixels, cursor and current-measure highlight, light/dark themes, offset/fit/anchor sync,
  note-level anchors for ritardandi.
- **v0.2** — cinematic style (artwork background, notes that light up, `--reveal wipe|pop`,
  `--glow`, opening and closing cards, page swaps that wait for held notes); assisted sync
  (`score2video sync`, `render --auto-sync`: spectral-flux onsets, Viterbi with smooth tempo and
  fermatas, beam search, Douglas-Peucker simplification); `--systems-per-page`, `--auto-layout`,
  scale that follows the video height; OpenCV renderer and `--jobs`; CI on Python 3.10–3.13.
  See [CHANGELOG](../CHANGELOG.md).
- **v0.3** — scrolling layouts (`--layout scroll|slide`), `--ahead`, vertical video
  (`--layout stack`, `--from`/`--to` excerpts).
- **v0.4** — sync that follows rubato: chroma DTW as a guide for the onset matching, onset chroma,
  chroma fallback for orchestral audio where few attacks can be heard.
- **v0.5** — sync measured on real recordings (MAESTRO piano with the ASAP annotations, Bach10
  chorales): waits for the final chord after a ritardando, starts on the first note instead of
  the noise before it, survives up to ten unheard attacks in a row; a sync report page
  (`<score>.sync.html`); a warning when Verovio's timemap goes backwards.
- **Next (0.6, unreleased)** — `score2video reduce`: orchestral reductions built from the
  composer's review of his own scores (melody over piano, blocks in two systems or three staves,
  layered climaxes on an expanded piano, harp/piano on their own grand staff, tuplets, grace
  notes, dynamics); empty staves hidden in the video; one system per screen; notation shrunk
  to fit tall systems. Faster sync (vectorised Viterbi), memory linear in the length (two-pass
  chroma DTW), the evaluation scripts in `eval/`, key changes followed when scrolling.

## 1. Close what is open

- ~~Test `sync` on recordings of human performances~~ done in v0.5 (MAESTRO, Bach10). What is left
  goes to the anchor editor: pieces where only about half the attacks are matched (Chopin
  op. 10 no. 12, Rachmaninoff op. 32 no. 5), the Bach10 fermatas where the chroma guide lags.
- Fine-tune the closing card.
- Validate `--jobs` on Windows.

## 2. Layout and checking tools

- ~~Scrolling layout~~ done: `--layout scroll` and `--layout slide`.
- ~~Vertical video~~ done: `--layout stack`, `--from`/`--to` excerpts.
- ~~Sync report~~ done: `sync` writes `<score>.sync.html` with the stretches worth checking.
- Fixture scores covering chords, tuplets, repeats, grand staff and pickup measures.
- ~~Key changes when scrolling~~ done: the fixed header follows them. Clef changes do not yet.
- Staves that come in and go out during the video (the composer's idea, 22/12): each passage with
  its own staves and scale, animated between them, instead of fixed systems. It would also free
  the reduction from fitting one static layout.

## 3. Orchestral scores

- ~~Rules of a good reduction from concrete passages~~ done in `reduce` (Yule, Cantiga do Mago).
  Next: compare with the composer's hand-made reduction of the Cantiga, measure by measure.
- ~~Several staves in the cinematic style~~ done: melody labelled, empty staves hidden.
- Melody ties between two lines moving together: break them by the motif coming back (link with
  the `motif-align` thesis work).

## 4. Anchor editor

- A simple web page to drag anchors over the waveform and save `anchors.json`: automatic sync
  suggests, the user corrects (starting from the stretches the report lists).
- ~~Two-pass chroma DTW~~ done: coarse path, then fine frames within 8 s of it, used above 60
  million cells (about 6.5 minutes against 6.5 minutes); forced on every piece it gives the same
  results on MAESTRO and Bach10. The
  Viterbi loop was vectorised too (several times faster, same result).

## 5. Job service (queue + workers)

- ~~Core ready for workers~~ done: `score2video.api` (functions instead of the CLI, progress
  callback, cancelling, report as JSON, note times, render options from JSON, stable ids).
- ~~App skeleton~~ done (`web/`, W1): FastAPI, PostgreSQL + Alembic, login with closed sign-up,
  projects, uploads straight to S3 (SeaweedFS locally) with pre-signed forms, docker-compose, its own CI.
- ~~First jobs~~ done (W2): RQ workers on the `fast` queue check each upload (defusedxml + `info`,
  ffprobe, image size) and run `sync`; progress goes to the page live (server-sent events + HTMX);
  each sync keeps its report (JSON + HTML) and a versioned set of anchors; jobs can be canceled
  and say why they failed (time limit, bad file).

Goal: rendering a video takes tens of seconds to minutes, so it should not run inside an HTTP request.
The point of this phase is the backend plumbing around the existing core, not new music features.

- **API** (FastAPI): `POST /jobs` (multipart: score, audio, options) returns `202` with a job id;
  `GET /jobs/{id}` returns status and progress; `GET /jobs/{id}/video` streams the result;
  `DELETE /jobs/{id}`.
- **Job states**: `queued → running → done | failed | cancelled`, with `progress` (0 to 1),
  timestamps and an error message.
- **Queue and workers**: RQ + Redis from the start (one step less when it has to scale). Two
  queues: `fast` (info, sync) and `render` (one worker, so renders do not fight for the CPU). RQ
  forks a process per job: each job's memory (Verovio, OpenCV) is freed when it ends.
  The worker calls the same `render` function the CLI uses, reporting progress through a callback.
- **Storage**: a `Storage` interface with a local-disk implementation first, then S3-compatible
  (SeaweedFS in docker-compose). Uploads and results get an expiry and a cleanup job.
- **Robustness**: file size and duration limits, per-job timeout, retries only for infrastructure
  failures (not for bad scores), idempotency key on `POST /jobs`, worker heartbeat so crashed jobs
  return to the queue.
- **Ops**: `docker-compose.yml` (api, workers, postgres, redis, s3), structured logs with the job id,
  `/healthz`, Prometheus metrics (queue depth, render time per minute of music).
- **Tests**: API tests with a test database; one end-to-end test that submits a job and downloads
  the video.

## 6. Deploy and measure

- Deploy the compose stack on a small VM, add a load test (k6 or locust) and record throughput:
  seconds of video rendered per CPU-second, and how the queue behaves under load.

Order: 1 → 2 → 3 → 4 → 5 → 6. If the goal is a backend portfolio first, 5 and 6 can come before 3.
