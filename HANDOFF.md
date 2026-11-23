# HANDOFF

Working notes so a fresh session can continue. Updated at every milestone.
The requirements are in `SPEC.md` (a copy of `reddit-miner-fable-prompt.md`) plus the user's
later instructions, summarised under "Decisions". Thread mode (AI analysis of one post) is
specified in `SPEC_THREAD_MODE.md` and built in five phases. User-facing documentation is
`README.md`.

## Status (2026-11-23)

| Milestone | State |
|---|---|
| Phase 1: engine + CLI | Done, approved |
| Phase 2: web UI (backend, six screens, browser tests, screenshots) | Done, approved |
| Compact export | Done, committed |
| Max comments per post, estimate from real comment counts | Done, committed |
| Queue position text, worker that survives errors, data-folder lock | Done, committed |
| Proof on real r/askreddit and r/bookkeeping data, new screenshots | Done, committed |
| Phase 3: Windows build with PyInstaller | Built and smoke-tested; see limits below |
| Thread mode phase 1: URL parser, thread fetch, CLI, Thread tab step 1 | Done, committed |
| Thread mode phase 1b: post images (detect, download, show, thread.md; vision slot in the spec) | Done, committed |
| Thread mode phase 2: provider layer, keys, model list, Settings section, `ai test` | Done, committed; waiting for the user's go-ahead |
| Thread mode phases 3-5 (scan/label/vision, report, proof) | Not started |

Next: thread mode phase 3 (scan, label, verify, cache, vision), after the user's go-ahead.

## What exists

- `src/reddit_miner/` engine and CLI:
  - `config.py` data folder, `config.yaml`, author hashing. `db.py` schema, upserts.
  - `api.py` Arctic Shift client (rate limit, retries). `fetch.py` resumable fetch, estimate,
    per-post comment cap, live time estimate, coverage report. `dump.py` `.zst` ingestion.
  - `clean.py` whitespace, mention scrubbing, tree rebuild. `extract.py` domains, money, brands.
  - `signals.py` phrase matching and scoring. `build.py` assembles threads.
  - `export.py` six export formats, compact export, chunk packing, export preview.
  - `stats.py`, `prompts.py`, `cli.py`.
- Web UI backend, a thin layer over the engine:
  - `jobs.py` job rows in SQLite, queue info, one worker thread that calls the engine.
  - `query.py` read-only queries. `server.py` FastAPI app, SSE, data-folder lock, `serve()`.
  - `web/` the built frontend (committed, so no Node at runtime).
- `frontend/` React + Vite + TypeScript + Tailwind source (`src/screens/*.tsx`).
- `packaging/launcher.py`, `packaging/build.bat` the Windows build.
- Thread mode (phase 1):
  - `thread_url.py` parses every post address form; `/s/` share links get one HEAD redirect.
  - `fetch_thread.py` downloads one post and its comments (`run`), resumes from
    `thread_posts.comments_cursor`, reads the cleaned tree (`load_tree`, adds `is_op`,
    `reply_count`, `parent`), `summary`, and writes `thread.md`.
  - `jobs.py` kind `thread_fetch`; server `POST /api/thread/fetch`, `GET /api/thread/<id>`,
    `GET /api/thread/<id>/comments`; CLI `reddit-miner thread fetch <url>`.
  - `frontend/src/screens/Thread.tsx` step 1 and a side reader (`ThreadReader`, takes `focus`).
- Thread mode (phase 2, AI provider), package `src/reddit_miner/llm/`:
  - `presets.py` OpenRouter, DeepSeek, Gemini, Custom; slots scan, label, synthesize, vision.
  - `keys.py` API keys in Windows Credential Manager via `keyring` (service `reddit-miner`,
    account `api-key:<provider>`). `key_hint` shows only the last 4 characters.
  - `pricing.py` `ModelInfo`, chars/4 estimates, costs; the OpenRouter model list
    (`GET <base>/models`, cached a week in `<data folder>/ai_models_openrouter.json`).
  - `settings.py` AI settings in config.yaml under `ai:` (per provider: base URL, slots,
    per-model context/prices/json mode/vision); slot fallback; `json_mode_for`.
  - `provider.py` interface (`complete_json`, `complete_text`), `Usage`, `LLMError`
    (plain message, details, kind), reasoning stripping, JSON extraction, image parts.
  - `openai_compat.py` the one provider: ladder, repair, retries, plain HTTP errors.
  - `fake.py` `FakeLLMServer` + `FakeProvider` (the real provider on an in-process fake API)
    and `canned` replies (good, malformed, repairable, reasoning-wrapped, wrong id, fake quote).
  - `service.py` the Settings view/update and the connection test.
  - Server: `GET/PUT /api/ai/settings`, `PUT/DELETE /api/ai/key`, `POST /api/ai/test`,
    `GET /api/ai/models`. CLI: `reddit-miner ai test [--slot]`.
  - UI: `frontend/src/screens/SettingsAI.tsx` (Settings, "AI provider" card); the sidebar
    footer on the Thread screen names the provider.
- Thread mode (phase 1b, post images):
  - `media.py`: `detect(raw)` (gallery, video thumbnail, direct image, preview fallback,
    crosspost parent), `fetch_media` (polite downloads, limits, statuses), `image_size`
    (reads PNG/JPEG/GIF/WebP headers; no imaging library). New table `thread_media`.
  - `GET /api/thread/<id>/media/<position>` serves a downloaded image.
  - `frontend/src/screens/ThreadMedia.tsx`: thumbnails and the click-to-enlarge viewer.
  - `tests/fixtures/arctic_media_posts.json`: real archive records (authors replaced) for
    1xyclzk (image), 1y1u2t0 and 100ffon (galleries, 100ffon with captions), 1y34c2q (video),
    1u4l9e (imgur image that is now removed).
- `tests/` 256 tests, no network, no real credential store: engine, `test_compact.py`, `test_fetch_cap.py`,
  `test_thread_url.py`, `test_thread_fetch.py`, `test_thread_media.py`, `test_llm.py`,
  `test_ai_api.py`,
  `test_safety.py`, `test_server.py`, and browser tests in `tests/ui/`.
  `tests/ui/take_screenshots.py` regenerates `docs/screenshots/`.
- Local data in the project folder (git-ignored): `config.yaml` (salt), `reddit_miner.db`,
  `signals.yaml`, `exports/bookkeeping/`, `exports/askreddit/`.

## How to run

```
.venv\Scripts\activate
python -m pytest                      # everything, about 45 seconds
reddit-miner ui                       # or double-click start.bat
cd frontend && npm run build          # after changing the UI; then commit src/reddit_miner/web
python tests/ui/take_screenshots.py --home . --out docs/screenshots --also-export askreddit
packaging\build.bat                   # builds dist\reddit-miner\reddit-miner.exe
```

The venv is Python 3.12.13 (`uv venv --python 3.12 .venv`, then
`uv pip install --python .venv/Scripts/python.exe -e ".[dev]"`). Node 24 is on this machine.

## Rebuilding the Windows program (Phase 3)

1. `uv pip install --python .venv\Scripts\python.exe pyinstaller` (once).
2. If the UI changed: `cd frontend && npm run build`.
3. `packaging\build.bat`. It runs PyInstaller in one-folder mode with
   `--collect-data reddit_miner` (the built UI and the default signal files) and
   `--collect-submodules uvicorn`. Output: `dist\reddit-miner\` (about 39 MB), not committed.
4. Copy the whole `dist\reddit-miner\` folder to the target PC and double-click
   `reddit-miner.exe`. A console window stays open while it runs; closing it stops the
   program. With arguments the exe is the command line tool (`reddit-miner.exe stats r/X`).
5. The packaged program keeps its data in `Documents\reddit-miner` unless
   `REDDIT_MINER_HOME` is set or a folder was chosen in Settings.

Tested on this machine: the exe, copied to another folder and started with a bare environment
(no Python on PATH), served the UI and its assets, the UI rendered in Edge with no JavaScript
errors, the packaged Dutch signal file loaded, a second start on the same data folder was
refused with the clear message, and `stats` worked through the exe.

## Decisions made

Engine:
- `--days N` = N x 24 hours ending now (UTC). `--until` includes that whole day.
- Count endpoint: `/api/time_series` with `key=r/<sub>/posts/count`, `precision=day`.
- The API's `after`/`before` are exclusive. Pagination asks for `after=cursor-1` and filters
  rows already seen. A thread's first comments page sends no `after` (the API rejects 0).
- The API sometimes answers HTTP 422 "Timeout. Maybe slow down a bit"; the client retries it.
- `top-posts` ranks by `score + num_comments`. Every post is stored; only posts whose
  comments were fetched (`comments_fetched_at`) become threads.
- `--max-comments-per-post` (default 1000, top-posts mode only, 0 = no cap). The archive
  only pages by time, so the cap keeps the earliest comments of a post, not the top-scored
  ones. Paging stops at the first page that reaches the cap, so a post can hold slightly more.
- Time estimate: the first one is an upper bound from the count endpoint, at 1.7 seconds per
  request (measured on real runs: 245 requests in 425 s, 255 in 469 s). After the posts
  phase it is rebuilt from each selected post's `num_comments`, the largest page the server
  has returned so far, and the measured seconds per request, and reported on every page.
- Removed posts: any `removed_by_category` means the body is treated as deleted.
  `--keep-mod-removed` (default off) stores the text for `moderator` and `automod_filtered`
  removals when the archive still has it; build uses it only if comments survive.
- Bot comments are dropped with the replies under them. Duplicate comment = same author,
  same text. Build scrubs `u/Name` to `u/[user]`; the raw tables keep the archived text.
- Author hash is `u_` + 6 hex characters. Tokens = characters / 4. `export --top` = 100.
- Compact export (`--compact N`): per thread the top N comments by score, every OP reply and
  every comment matching one of the thread's signal phrases (noise-filter phrases do not
  count). One `[parent omitted]` line stands in for a dropped parent; a dropped deleted
  parent stays `[deleted parent]`. Threads get `comments_shown` and `comments_total` in
  `threads.jsonl` and a "Showing X of Y comments" line in Markdown. `pain_candidates.csv`
  is not affected. Default: off, or 40 when the project has more than 20,000 comments;
  `--compact 0` forces a full export.
- Chunk packing: each chunk starts with the best-ranked unplaced thread, then is filled with
  the next-ranked threads that still fit whole, so a chunk can hold ranks like "1, 3, 34".

Web UI:
- Jobs run in a worker thread inside the server process. One job runs at a time.
- A run started from the UI is fetch followed by build. Export is separate.
- Pause/cancel take effect after the page being downloaded. On start-up every queued or
  running job becomes paused.
- A queued job reports `queue: {position, jobs_ahead, waiting_for}`; the Run screen shows
  "Waiting for Download of r/x to finish (position 1 in the queue)".
- The worker loop catches any error in a turn, marks that job failed with a plain message
  and the exception text as details, opens a fresh connection and carries on.
- One server per data folder: an OS file lock on `reddit_miner.lock` (released automatically
  if the process dies). `reddit-miner ui` prints a clear message and exits with code 1.
- No stats screen in the spec, so the removed share is on the Run screen and Projects list.
- The Signals screen edits all seven lists (the spec says four).
- Export screen: Compact checkbox, "Top comments per thread", and a preview of threads,
  chunks, total tokens and comments included, from `GET /api/projects/<sub>/export-preview`.
- Changing the data folder writes `~/.reddit-miner/data_folder.txt` and needs a restart.
- The server refuses requests whose Host or Origin is not 127.0.0.1/localhost.

Thread mode:
- The post is fetched with `/api/posts/ids?ids=<id>`, comments with the same time-paged
  `/api/comments/search?link_id=` as subreddit mode. Default cap 5,000 comments (the earliest).
- Thread fetch never sets `posts.comments_fetched_at`, so a subreddit build ignores posts that
  were only fetched in thread mode. Progress is in the new table `thread_posts` (the spec lists
  three new tables for later phases; this fourth one holds the download state).
- A subreddit whose only posts came from thread mode is not listed under Projects. Subreddit
  views (`/api/jobs?subreddit=`, the project's last job, "one active job per subreddit") only
  look at fetch/build/export jobs; thread jobs are found by `params.post_id`.
- Before a thread job is queued, the server asks the archive for the post once, so a wrong or
  missing post fails at once with a plain message, and redd.it links get their subreddit.
- Duplicates (same author, same text) are found inside the thread only.
- `thread.md` goes to `exports/<sub>/analyses/<post_id>/thread.md`. Analyses will go to
  `exports/<sub>/analyses/<post_id>_<analysis_id>/` as the spec says.
- Reddit comment ids are now up to 13 characters (`19srbpisg6m79`); ids are accepted up to 16.
- Reddit's `num_comments` is a snapshot, so more comments than counted can be downloaded
  (example post: 214 of 189). The UI and CLI say so instead of showing 113% coverage.
- The Thread screen keeps the post in the address: `#/thread?post=<id>`.
- Images (phase 1b): the download goes comments -> media -> done (`thread_posts.phase`), so a
  pause during images resumes without downloading the comments again. The largest size is the
  original (`i.redd.it/<media id>.<ext>` for galleries, the post URL for direct images); the
  archive's preview URL is tried when the original fails. Max 10 images (the rest are
  recorded as `skipped`), max 10 MB each, at `rate_limit_per_sec` (default 1/s), plain
  User-Agent, no login. A redirect to imgur's `removed.png` or HTTP 403/404/410 = `gone`.
  `http://` imgur and redd.it links are upgraded to https. Files go to
  `exports/<sub>/analyses/<post_id>/media/NN_<media id or "image">.<ext>`; `local_path` is
  stored relative to the data folder. An already downloaded image with the same URL is not
  downloaded again. Videos: only the preview image, never the video.
- `tests/conftest.py`'s `server` fixture makes every image download fail loudly unless a test
  installs its own fake image host, so no test can reach the network.
- AI provider (phase 2):
  - No native Anthropic provider: Claude is reached through OpenRouter (the spec allows this).
  - Structured output: the first rung is per model. OpenRouter: `structured_outputs` in the
    model list -> json_schema, `response_format` -> json_object, neither -> plain prompt,
    unknown model -> json_object. DeepSeek and Custom start at json_object, Gemini at
    json_schema. The user can force a rung per model. A 400/422 answer to a response_format
    steps down one rung and is remembered for that provider object. json_schema is sent with
    `strict: false`. The schema is also written into the system prompt, for weak models.
  - A reply is used only after reasoning is removed: `<think>`, `<thinking>`, `<reasoning>`
    blocks; an unclosed one at the start means the whole reply is reasoning (then the repair
    call runs). Separate reasoning fields in the API answer are ignored.
  - One repair call quotes the problem (not JSON, or the pydantic errors). Failure after that
    raises `StructuredOutputError`; every error carries the usage spent so far.
  - Retries: 429, 5xx and network errors, 4 retries, backoff 2, 4, 8, 16 s (max 60) or
    `Retry-After`. 401/403 = key refused, 402 = no credit, 404 or "not a valid model" =
    unknown model.
  - Cost: OpenRouter is asked for `usage.cost` and that number is used; otherwise tokens x the
    model's prices; with no prices the cost is `None` ("unknown"), not $0. Missing `usage`
    falls back to chars/4 and is marked estimated.
  - The "Custom" provider may have no key (local servers); the others refuse to send without.
  - Settings keeps one block per provider, so switching between OpenRouter and DeepSeek keeps
    each one's key, models and prices. "Use one model for scan, label and synthesize" saves only
    the scan slot; label and synthesize fall back to it.
  - Defaults: parallel batches 2 (1-8), budget cap $0.50 (up to $100), skip low-value on.
  - `tests/conftest.py` has an autouse fixture: an in-memory keyring and AI hosts that fail
    loudly, so no test reaches Windows Credential Manager or a provider.
  - `packaging/build.bat` now collects keyring (`--collect-submodules keyring
    --copy-metadata keyring`). Not rebuilt yet; that is phase 5.
  - `keyring` was installed into .venv with `uv pip install keyring` only: a full
    `uv pip install -e .` failed while a reddit-miner window held `.venv\Scripts\reddit-miner.exe`.
- SPEC_THREAD_MODE.md now has a fourth model slot "vision" and a "Post images" section for
  phase 3 (one cached structured description per image, appended to the post text for scan,
  label and synthesize; a clear warning when no vision model is set).

## Real-data results (2026-11-16)

- r/askreddit (7,072 posts, 59,514 comments, 123 threads): compact export = 123 threads in
  `threads.jsonl` (about 653k tokens), 100 threads in 18 chunks, about 435k tokens, 6,698 of
  57,340 comments. The same export without compact is 121 chunks and about 2.53M tokens.
- r/bookkeeping: 74 threads, 6 chunks, about 134k tokens, 49 CSV rows, as before.
- Thread mode (2026-11-23), the spec's example post 1xyclzk: 189 comments counted by the
  archive, 214 downloaded in 3 pages (5.5 s), 214 after cleaning, 0 removed, tree depth 10,
  41 top-level comments, 3 OP replies. `exports/nootopics/analyses/1xyclzk/thread.md`.
  Phase 1b: its image (a tier list of nootropics, S to D) downloaded at full size,
  1784x1222, 1.1 MB, from i.redd.it. Also live: 100ffon, 7 of 7 gallery images with
  captions; 1u4l9e, the imgur image reported as removed. Screenshots in
  `docs/screenshots/thread/1b-*.jpg`.
- Phase 2 (2026-11-23), live: the OpenRouter model list (476 models) loads and is searchable;
  a request with a made-up key to the real OpenRouter API came back as "OpenRouter refused
  the API key" (HTTP 401). A real key was never entered, so a successful live completion is
  not verified yet. Screenshots `docs/screenshots/thread/2-*.jpg`.

## Known limits and things not verified

- Compact still keeps every signal-matching comment, so the highest-ranked threads show far
  more than N (r/askreddit's top thread: 317 of 4,906). If chunks need to shrink further, a
  cap on signal matches per thread would be the next step; the user has not asked for it.
- The comment cap and the new estimate were tested against the recorded data only, not on a
  new live download.
- The exe was tested on this development PC, not on a PC without Python. Opening the browser
  automatically from the exe and a real double-click were not exercised (it was started from
  a shell with `ui --no-browser`). Windows SmartScreen may warn about an unsigned exe.
- Not verified live: `--comments all`, the over-2-hours stop on a real huge subreddit, a
  full-size monthly dump, `--lang nl` on real Dutch data.
- Brand candidates are noisy. r/Bookkeeping: about 83% of posts are removed in the archive.
- Build and export jobs cannot be paused (they take seconds).
