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

## 3. Orchestral scores

- Agree on the rules of a good reduction from concrete passages first (where the existing
  reduction falls short), then decide whether a `reduce` command belongs in this tool.
- Cinematic display of several staves: melody staff labelled with its instrument, empty staves
  hidden, highlight per staff.

## 4. Anchor editor

- A simple web page to drag anchors over the waveform and save `anchors.json`: automatic sync
  suggests, the user corrects (starting from the stretches the report lists).
- Before serving it: a two-pass chroma DTW (coarse path, then fine frames in a band around it), so
  memory grows with the duration instead of its square. (The Viterbi loop, ~30 s a piece with
  `MAX_SKIP = 10`, was vectorised after 0.5.0: several times faster, same result.)

## 5. Job service (queue + workers)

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

## 6. Deploy and measure

- Deploy the compose stack on a small VM, add a load test (k6 or locust) and record throughput:
  seconds of video rendered per CPU-second, and how the queue behaves under load.

Order: 1 → 2 → 3 → 4 → 5 → 6. If the goal is a backend portfolio first, 5 and 6 can come before 3.
