# HANDOFF

Working notes so a fresh session can continue. Updated at every milestone.
The requirements are in `SPEC.md` (a copy of `reddit-miner-fable-prompt.md`). User-facing
documentation is `README.md`.

## Status

| Milestone | State |
|---|---|
| Phase 1: engine + CLI | Done, approved by the user, committed |
| Phase 1 follow-ups (mention scrubbing, `--keep-mod-removed`) | Done, committed |
| Phase 2a: FastAPI backend, background jobs, SSE | Done, committed |
| Phase 2b: React UI, six screens, `reddit-miner ui`, `start.bat` | Done, committed |
| Phase 2c: Playwright UI tests and screenshots with real r/Bookkeeping data | Done, committed; waiting for the user's review |
| Phase 3: Windows packaging (optional) | Not started; needs the user's go-ahead |

## What exists

- `src/reddit_miner/` engine and CLI (Phase 1):
  - `config.py` data folder, `config.yaml`, author hashing. `db.py` schema, upserts.
  - `api.py` Arctic Shift client (rate limit, retries). `fetch.py` resumable fetch, estimate,
    coverage report, progress/stop callbacks. `dump.py` `.zst` ingestion.
  - `clean.py` whitespace, mention scrubbing, tree rebuild. `extract.py` domains, money, brands.
  - `signals.py` phrase matching and scoring. `build.py` assembles threads.
  - `export.py` six export formats (selectable). `stats.py`. `prompts.py`. `cli.py`.
  - `defaults/signals.yaml`, `defaults/signals.nl.yaml` packaged phrase lists.
- Web UI backend (Phase 2), a thin layer; all logic stays in the engine:
  - `jobs.py` job rows in SQLite plus one worker thread that calls the engine.
  - `query.py` read-only queries (projects, thread list with FTS search, research pack).
  - `server.py` FastAPI app (`create_app`), routes, SSE, static files, `serve()`.
  - `web/` the built frontend (committed, so no Node at runtime).
- `frontend/` React + Vite + TypeScript + Tailwind source. `src/screens/*.tsx` are the six
  screens, `src/ui.tsx` shared components, `src/api.ts` the typed client, `src/lib/dates.ts`
  the date presets (unit-tested in `dates.test.ts`).
- `tests/` 110 tests, no network. `conftest.py` has `FakeArcticShift`, which replays
  responses recorded from the real API. `test_server.py` covers the backend, `tests/ui/`
  the browser tests. `tests/ui/take_screenshots.py` regenerates `docs/screenshots/`.
- Local data in the project folder (git-ignored): `config.yaml` (salt), `reddit_miner.db`,
  `signals.yaml`, `exports/bookkeeping/`.

## How to run

```
.venv\Scripts\activate
python -m pytest                      # everything, about 30 seconds
reddit-miner ui                       # or double-click start.bat
cd frontend && npm run build          # after changing the UI; then commit src/reddit_miner/web
python tests/ui/take_screenshots.py --home . --out docs/screenshots
```

The venv is Python 3.12.13 (`uv venv --python 3.12 .venv`, then
`uv pip install --python .venv/Scripts/python.exe -e ".[dev]"`). Node 24 is on this machine.

## Decisions made (where the spec was silent)

Engine:
- `--days N` = N x 24 hours ending now (UTC). `--until` includes that whole day.
- Count endpoint: `/api/time_series` with `key=r/<sub>/posts/count`, `precision=day`.
- The API's `after`/`before` are exclusive. Pagination asks for `after=cursor-1` and filters
  rows already seen. A thread's first comments page sends no `after` (the API rejects 0).
- The API sometimes answers HTTP 422 "Timeout. Maybe slow down a bit"; the client retries it.
- `top-posts` ranks by `score + num_comments`. Every post is stored; only posts whose
  comments were fetched (`comments_fetched_at`) become threads.
- Removed posts: any `removed_by_category` means the body is treated as deleted.
  `--keep-mod-removed` (default off) stores the text for `moderator` and `automod_filtered`
  removals when the archive still has it; build uses it only if comments survive.
- Bot comments are dropped with the replies under them. Duplicate comment = same author,
  same text. Build scrubs `u/Name` to `u/[user]`; the raw tables keep the archived text.
- Author hash is `u_` + 6 hex characters. Tokens = characters / 4. `export --top` = 100.

Web UI:
- Jobs run in a worker thread inside the server process, not a subprocess: simpler, testable
  with the fake API, and state is in SQLite either way. One job runs at a time.
- A "run" started from the UI is fetch followed by build. Export is separate (Export screen).
- Pause/cancel take effect after the page being downloaded. On start-up every queued or
  running job becomes paused (never restarted automatically).
- The spec names no stats screen, so the "removed share" is shown in the Run screen's
  "Data summary" card and as a column in the Projects list.
- The spec's Signals screen says "four phrase lists"; there are seven, and all are editable.
- "Research pack" = threads ticked on the Threads screen (table `pack_items`). Export can
  build `threads_md/` and `chunks/` from the pack instead of the top N.
- "Copy for LLM" copies the chosen lens prompt plus the next chunk; the position is kept in
  the page (it restarts at chunk 1 after a reload).
- The language chosen on the Signals or Settings screen is the one builds use.
- Changing the data folder writes `~/.reddit-miner/data_folder.txt` and needs a restart.
  Order: `REDDIT_MINER_HOME`, then that file, then the current folder. Data is not moved.
- The server refuses requests whose Host or Origin is not 127.0.0.1/localhost.
- No web fonts or other outside requests: the font is Inter if installed, else the system UI
  font. Icons are lucide-react, bundled at build time.
- UI tests drive an installed Edge (`channel="msedge"`), so no browser download.

## Known limits

- Not verified live: `--comments all`, the over-2-hours stop on a real huge subreddit, a
  full-size monthly dump, `--lang nl` on real Dutch data.
- Brand candidates are noisy (acronyms such as CPA, AP). Labelled low confidence.
- r/Bookkeeping: about 83% of posts are removed in the archive, so few posts become threads.
- `start.bat` shows a console window while the program runs (Phase 3 would remove that).
- Build and export jobs cannot be paused (they take seconds).
- Posts fetched before the `removed_by` column existed have no removal reason; a new fetch
  of the same window fills it in.

## What is left

- User review of Phase 2 (screenshots in `docs/screenshots/`).
- Phase 3 (optional, only on the user's go-ahead): package for Windows as a double-click app
  (PyInstaller + pywebview, or the plain launcher if that fails). Note for whoever does it:
  `server.serve()` is the entry point; the worker is a thread, so no child process to bundle;
  `WEB_DIR` and `defaults/` must be included as data files.
