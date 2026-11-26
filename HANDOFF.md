# HANDOFF

Working notes so a fresh session can continue. Updated at every milestone.
The requirements are in `SPEC.md` plus the user's
later instructions, summarised under "Decisions". Thread mode (AI analysis of one post) is
specified in `SPEC_THREAD_MODE.md` and built in five phases. User-facing documentation is
`README.md`.

## Status (2026-11-26)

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
| Thread mode phase 2: provider layer, keys, model list, Settings section, `ai test` | Done, committed |
| Thread mode phase 3: vision, scan, awaiting_input, labels, verify, cache, budget, steps 2-3 UI | Done, committed |
| Thread mode phase 4: aggregate, synthesize, report, exports, Change goal, report tabs, history | Done, committed |
| Thread mode phase 5: Analyze button, CLI, README, proof script, screenshot script, exe rebuilt | Done, committed |
| Thread mode phase 5: live proof on the example URL (DeepSeek, at the user's choice) | Done, committed |
| Installer: Setup.exe wizard (Inno Setup), tray program without console, CLI exe | Done, committed |
| Public release: https://github.com/Haisenb/reddit-miner (MIT, release v0.1.0 with the installer) | Done 2026-11-27. History rewritten to the GitHub noreply email (local `backup-before-rewrite` branch keeps the old one; delete it, never push it). CI workflow `.github/workflows/tests.yml` is committed locally but needs the `workflow` token scope to push: `gh auth refresh -h github.com -s workflow`, then `git push` |

Thread mode is complete. The Windows installer is built and tested (see "Rebuilding the Windows
program and installer"). Nothing is in progress; the next step is the user's review.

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
- `packaging/` the Windows build and installer: `reddit-miner.spec`, `tray_app.py`,
  `launcher.py`, `installer.iss`, `make_icon.py`, `reddit-miner.ico`, `build.bat`.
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
- Thread mode (phase 3, analysis), package `src/reddit_miner/analysis/`:
  - `schemas.py` pydantic schemas for vision, scan and labels; `SCHEMA_VERSION = 1`.
  - `prompts/thread_vision.md`, `thread_scan.md`, `thread_label.md` (shipped as package
    data); each says the post and comments are data, instructions in them are ignored.
  - `context.py` `ThreadContext`: ids p0, c1..cN (tree order, placeholders included), the
    compact line format, post block (image descriptions before the body, 2,000-token cut),
    low-value skip, scan sample, token-sized label batches with parent chains.
  - `verify.py` quote/id checks, `Entities` (merge by normalised name and alias), and the
    cache format (Reddit ids and entity names instead of per-analysis ids, plus a text hash).
  - `budget.py` reservations against the cap; `BudgetReached`.
  - `vision.py` pass 0, `scan.py` pass 1, `label.py` pass 2 (parallel, cache, retry).
  - `runner.py` analyses rows: create (readiness checks), scan_estimate, run_scan, set_goal,
    label_estimate, run_analyze, set_budget, labels. `make_provider` is the seam tests replace.
  - New tables `analyses`, `analysis_labels` (the cache), `analysis_reports` (empty until
    phase 4), `analysis_media` (vision cache).
  - Jobs `thread_scan` (ends in status `awaiting_input`) and `thread_analyze`.
  - Server: `GET /api/thread/<id>/scan-estimate`, `POST /api/thread/<id>/scan`,
    `GET /api/analyses/<id>`, `GET .../estimate?skip_low_value=`, `POST .../goal`,
    `POST .../budget`, `GET .../labels`; `GET /api/thread/<id>` lists the post's analyses.
  - UI: `frontend/src/screens/ThreadAnalysis.tsx` (steps 2 Scan and 3 Run).
- Thread mode (phase 4, report), in `src/reddit_miner/analysis/`:
  - `aggregate.py` every count, pure Python (formulas in its docstring and in report.md).
  - `synthesize.py` + `prompts/thread_synthesize.md` pass 3: input is the computed tables,
    the labels' one-line claims, goal and situation, never comment text; returns the answer,
    reason clusters and argument topics/sides/resolved; ids checked.
  - `report.py` builds report.json, renders report.md (Answer, Caveats, Stances, Outcomes and
    reasons, Conditions, Arguments, Analytics, Method and coverage; every comment id is a link
    to that comment), `report_for_llm.md`, writes the export folder, and `check_report()`
    recomputes every section from labels.jsonl and checks every quote.
  - `runner.write_report` (called at the end of `run_analyze`), `get_report`, `export`,
    `change_goal`.
  - Server: `GET /api/analyses/<id>/report` (report, markdown, LLM copy, export dir),
    `POST /api/analyses/<id>/change-goal`, `POST /api/analyses/<id>/export` (opens the folder).
  - UI: `frontend/src/screens/ThreadReport.tsx` (4. Report with tabs Answer, Stances,
    Outcomes & conditions, Arguments, Analytics, Raw labels; Change goal, Export, Copy report
    for LLM; 5. History).
- Thread mode (phase 5):
  - Threads screen reader: "Analyze with AI" opens `#/thread?post=<id>`; a subreddit-mode post
    has its comments already, so the Thread screen goes straight to step 2.
  - CLI `thread scan`, `thread analyze`, `thread report` (`cli.py`). `analyze` continues a
    paused or failed analysis, uses an awaiting one, makes a Change goal analysis from a
    finished one, or scans first. It asks before spending unless `--yes`.
  - `scripts/check_analysis.py <id>`: recounts report.json from labels.jsonl, checks every
    quote and searches the data folder for saved API keys (never printing them).
  - `tests/ui/take_thread_screenshots.py`: the four steps, light and dark.
- Thread mode (phase 1b, post images):
  - `media.py`: `detect(raw)` (gallery, video thumbnail, direct image, preview fallback,
    crosspost parent), `fetch_media` (polite downloads, limits, statuses), `image_size`
    (reads PNG/JPEG/GIF/WebP headers; no imaging library). New table `thread_media`.
  - `GET /api/thread/<id>/media/<position>` serves a downloaded image.
  - `frontend/src/screens/ThreadMedia.tsx`: thumbnails and the click-to-enlarge viewer.
  - `tests/fixtures/arctic_media_posts.json`: real archive records (authors replaced) for
    1xyclzk (image), 1y1u2t0 and 100ffon (galleries, 100ffon with captions), 1y34c2q (video),
    1u4l9e (imgur image that is now removed).
- `tests/` 313 tests, no network, no real credential store: engine, `test_compact.py`, `test_fetch_cap.py`,
  `test_thread_url.py`, `test_thread_fetch.py`, `test_thread_media.py`, `test_llm.py`,
  `test_ai_api.py`, `test_aggregate.py` (every formula on a hand-built thread whose expected
  numbers were worked out by hand), `test_report.py`, `test_thread_cli.py`,
  `test_analysis.py` (with `analysis_fakes.py`: a fake model that answers
  each pass from what it was sent and can misbehave on purpose),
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

## Rebuilding the Windows program and installer

1. Once: `uv pip install --python .venv\Scripts\python.exe -e ".[package]"` (PyInstaller,
   pystray, Pillow) and `winget install JRSoftware.InnoSetup` (Inno Setup 6, a user install in
   `%LOCALAPPDATA%\Programs\Inno Setup 6`; build.bat also looks in Program Files (x86)).
2. If the UI changed: `cd frontend && npm run build`. If the favicon changed:
   `python packaging\make_icon.py` (renders `packaging\reddit-miner.ico` with Edge).
3. `packaging\build.bat`:
   - PyInstaller with `packaging\reddit-miner.spec` gives `dist\reddit-miner\`, two programs
     sharing `_internal\`: `Reddit Miner.exe` (`packaging\tray_app.py`, windowed) and
     `reddit-miner-cli.exe` (`packaging\launcher.py`, console; no arguments = UI in a console).
   - ISCC with `packaging\installer.iss` and `/DAppVersion=` from `reddit_miner.__version__`
     gives `dist\RedditMiner-Setup-<version>.exe` (about 35 MB). Nothing in dist is committed.
4. Give people the Setup.exe. For a new release bump `__version__` and pyproject; never change
   the AppId GUID in installer.iss, so new versions install over old ones.
5. Data stays in `Documents\reddit-miner` unless `REDDIT_MINER_HOME` is set or a folder was
   chosen in Settings.

The desktop program (`tray_app.py`): no console; output goes to `<data folder>\reddit-miner.log`
(rotated past 2 MB). It reuses a running copy only if that copy serves the same data folder
(checked with `/api/health`), otherwise it picks a free port. uvicorn runs in a thread; the
pystray icon has Open (default, left click), Open data folder and Quit (asks first if jobs are
queued or running). Start-up errors and questions are always-on-top message boxes. Started with
arguments, it points to reddit-miner-cli.exe.

The installer: all users, Program Files, admin prompt (the user's choice), Start menu entry,
optional desktop shortcut (ticked by default); "Launch" on the last page runs as the original
user, so the program uses their Documents and Credential Manager. Before installing or
uninstalling it stops running copies with taskkill. Uninstall keeps `Documents\reddit-miner` and
says so. Not code-signed: SmartScreen warns on other PCs ("More info", then "Run anyway").

Tested 2026-11-26 on this machine: the unpacked `Reddit Miner.exe` with a scratch data folder
(no console, served the UI on a free port next to the dev copy on 8765, a second start exited
and reused it, log written); `reddit-miner-cli.exe stats` works; Quit pressed in code on a real
pystray icon returned in about 3 s and released the lock. The user ran the wizard twice (fresh
install, then over a running copy, which was stopped and replaced), saw the browser open and the
tray icon, and Quit removed it (log says "Quitting", no process left). Uninstall removed the
folder, both shortcuts and the Apps entry, showed the data note, and left the data file
byte-identical. Not tested: another PC, a non-admin account, Windows 10, SmartScreen on a
downloaded copy.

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
- Analysis (phase 3):
  - The models, prices and settings (skip low value, parallel batches) are fixed when an
    analysis is created, so changing Settings later does not change a running analysis. The key
    and base URL are read at run time.
  - An analysis does not start without a key (except Custom), a scan model and prices for every
    model it will use ("use 0 for a free or local model"): without prices the cap cannot work.
  - Budget: before every model call its estimated cost is reserved; if spent + reserved +
    estimate would pass the cap, no new call starts, running batches finish and are kept, the
    job pauses (`error_details = "budget"`, analysis status `paused_budget`). Raising the cap
    (must be above what is spent) and resuming continues with the cached labels.
  - Batches: at most 50% of the label model's context and at most 150 comments, and also at
    most 50 comments so the labels fit an 8,192-token output limit (about 130 tokens per
    label); max_tokens for a label call is 8,192 at most. Batches follow tree order and close
    early at a new top-level comment once 70% full, so subtrees stay together.
  - The scan sample is the most upvoted comments within 40% of the scan model's context, and
    never more than 50,000 tokens (cost). On the example post: 208 of 214 comments.
  - Labels for ids that were not asked for are dropped (counted as unknown ids). Missing ids are
    retried once in their own smaller batch. A batch whose answer fails twice is counted as
    failed and the run continues; key, credit, model and settings errors stop the run.
  - Cache key (Reddit comment id, schema version, label model); a cached label is reused only
    while the comment's normalised text hash is unchanged. The analysis's labels are read back
    from the cache (`runner.labels`).
  - Vision: one call for all uncached images (largest first, at most 15 MB and half the vision
    model's context); a failed vision call is a warning and the analysis continues. Cached per
    (image sha256, schema version, model).
  - The ladder no longer steps down on any HTTP 400: only when the error mentions
    response_format, json, schema or structured (a max_tokens error must not change the mode).
  - "My situation" can be given before the scan (API/CLI) and is always taken at the goal step.
  - Option chips use the scan's own option text as the goal: "<title>. <why>". A free goal
    text is supported by the API (`goal`) for the CLI; the UI offers only the options, as specced.
  - In the UI a comment id (c12) opens the reader at that comment.
- Report (phase 4):
  - Argument thread = a TOP-LEVEL comment and its subtree with at least 3 non-noise labelled
    comments that dispute or correct (the spec says "a root comment plus its subtree"; using
    top-level roots avoids nested duplicates). Participants and replies count non-noise
    labelled comments (plus the root's author).
  - "Disputes" always includes "corrects" (the argument threshold names both; the contested
    score uses the same count). Contested score replies = direct replies that have a non-noise
    label; comments with a score of 0 are not listed. Top lists hold 5 items.
  - Outcomes without an entity are not in outcomes_by_entity; not_tried and none are not
    outcomes. A condition row is (condition, the comment's outcome entity); its outcome counts
    count each comment once; the name shown is the most common spelling.
  - Reason clusters from the model are recounted: a cluster keeps only ids that really have
    that entity and outcome, each id once; the rest become "other reasons". Argument sides keep
    only ids inside the thread; total_score is computed.
  - Unknown ids/eids in the answer, clusters and argument notes are removed and counted in a
    warning (`ids_dropped`).
  - Health/money/legal: the model sets `topic_kind`; Python then puts a fixed caveat first,
    with the computed personal-experience and opinion counts. The prompt tells the model to
    describe what commenters report, never to advise.
  - report.json also holds `entities`, `meta.comments` (cid -> Reddit id), `meta.tree` and
    `meta.llm_groupings`, so `check_report()` can recompute everything from labels.jsonl,
    which holds each label with its comment text, score, parent and reply count.
  - Change goal makes a NEW analysis (settings.based_on = the old id) with the same scan,
    entities, models and budget; all its labels come from the cache, so its cost is the answer
    only. History lists it as "new goal for N". A failed answer can be resumed: labels are not
    redone.
  - Export folder `exports/<sub>/analyses/<post_id>_<analysis_id>/`: report.json, report.md,
    report_for_llm.md, labels.jsonl, thread.md (its image links point to
    `../<post_id>/media/`). Files are written when the analysis finishes; Export rewrites them
    and opens the folder.
  - Analyses finished before phase 4 stay "labelled" without a report; Change goal on them
    writes one.
- Phase 5:
  - `thread scan --model ID` replaces the scan, label and synthesize models of that analysis
    (the spec's default is one model for all three); the vision model stays.
  - The CLI downloads the post first when it is not in the database.
  - README was rewritten to fit both modes in 113 lines.
  - The packaged exe (rebuilt 2026-11-25 after the live run, about 40 MB) has the thread
    commands and the prompt files, and reads Windows Credential Manager (checked with the saved
    Gemini key against a closed local port, so nothing was sent). `build.bat` collects keyring.
  - Live proof provider: the user chose DeepSeek (their key is saved; an OpenRouter key never
    was). Model `deepseek-flash` for text and the image (it accepts images), prices set at
    DeepSeek's PEAK rates ($0.30 in / $1.20 out per M) so the cap is never underestimated.
  - DeepSeek's `deepseek-flash` thinks by default and its hidden reasoning counts against
    max_tokens: in the first live run (analysis 1) the vision call and 4 of 5 label batches were
    cut off ($0.149 spent, mostly reasoning). The DeepSeek preset now sends
    `"thinking": {"type": "disabled"}` (presets.py `extra_body`); checked live: 13 instead of
    66 output tokens for the same tiny answer. The vision call now gets max_tokens 8192.
  - The answer must not show internal ids: the prompt says so and `report.strip_eids()` removes
    "e3 KW-6356" / "KW-6356 (e3)" / lone "e3" from the answer text. Comment ids written in the
    answer's prose become links in report.md and clickable ids in the UI.
  - Analysis 1's 50 cached labels (made with thinking on) were removed before the proof run, so
    analysis 2 is a genuine full run. Analysis 1 stays in History as the failed attempt.
  - The sentiment chart needs an explicit key order: JavaScript puts "0", "1", "2" before
    "-2", "-1".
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
- Thread mode live proof (2026-11-25, DeepSeek `deepseek-flash`, cap $0.25), example post
  1xyclzk re-fetched: 269 comments in the archive, 266 downloaded, 266 after cleaning, depth 11,
  1 image. Logs in `docs/proof/thread-live-run-{1,2,3}.log`.
  - Analysis 2 (fresh scan, default option "Which compounds are actually worth trying, and for
    what"): image described, 5 options, 31 entities; labelled 242 of 266, skipped 24 as low
    value, 1 quote nulled, 0 unknown ids, 0 failed batches. Cost $0.0708 (vision $0.0024, scan
    $0.0075, labels $0.0531, answer $0.0078), 71,778 input and 41,019 output tokens, 9 calls.
  - Analysis 3 (Change goal to option c, safety, with a situation): 242 of 242 labels from the
    cache, 1 model call, $0.0076, all of it the answer.
  - `scripts/check_analysis.py 2` and `3`: every section recounts identically from
    labels.jsonl, all 241 quotes are exact pieces of their comments, and neither saved key
    (deepseek, gemini) appears in any of the 11,463 files under D:\reddit-miner.
  - Screenshots of the four steps, light and dark: `docs/screenshots/thread/5-*.png` (made on a
    copy of the data folder; the user's own reddit-miner held the lock).
- Phase 2 (2026-11-23), live: the OpenRouter model list (476 models) loads and is searchable;
  a request with a made-up key to the real OpenRouter API came back as "OpenRouter refused
  the API key" (HTTP 401). A real key was never entered, so a successful live completion is
  not verified yet. Screenshots `docs/screenshots/thread/2-*.jpg`.
- Phase 3 (2026-11-23): checked in the UI on the real example post (214 comments, its real
  image) against a local OpenAI-compatible fake server (`Custom` provider on 127.0.0.1) that
  answers with the test suite's fake model: estimate before Scan, image description, scan
  result, option chips, label estimate (197 to label, 17 skipped, 4 batches), live progress,
  labels with the reader jumping to a comment, a $0.03 cap pausing after one batch and
  "Raise cap and resume" finishing with 50 labels reused. Not run against a real model yet (no
  key entered). Screenshots `docs/screenshots/thread/3-*.jpg`. The local fake counts a base64
  image as text tokens, so its costs are far higher than a real provider's.
- Phase 4 (2026-11-25): same setup (local fake model, real example post). Analysis 3 ran to a
  report; Change goal made analysis 4 for $0.0024 (answer only) against $0.0085; the export of
  analysis 4 passed `check_report` (197 labels, 197 quotes, no problems). All tabs, Change goal
  and History checked in the browser; screenshots `docs/screenshots/thread/4-*.jpg`. Not run
  against a real model yet.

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
