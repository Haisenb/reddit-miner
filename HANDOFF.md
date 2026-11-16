# HANDOFF

Working notes so a fresh session can continue. Updated at every milestone.
The requirements are in `SPEC.md` (a copy of `reddit-miner-fable-prompt.md`). User-facing
documentation is `README.md`.

## Status

| Milestone | State |
|---|---|
| Phase 1: engine + CLI | Done, approved by the user, committed |
| Phase 1 follow-ups (mention scrubbing, `--keep-mod-removed`) | Done, committed |
| Phase 2a: FastAPI backend, background jobs, SSE | Not started |
| Phase 2b: React UI, six screens | Not started |
| Phase 2c: Playwright UI tests and screenshots with real r/Bookkeeping data | Not started |
| Phase 3: Windows packaging (optional) | Not started; needs the user's go-ahead |

## What exists

- `src/reddit_miner/` the engine and CLI:
  - `config.py` data folder, `config.yaml`, author hashing. `db.py` schema, upserts.
  - `api.py` Arctic Shift client (rate limit, retries). `fetch.py` resumable fetch, estimate,
    coverage report. `dump.py` `.zst` ingestion.
  - `clean.py` whitespace, mention scrubbing, tree rebuild. `extract.py` domains, money, brands.
  - `signals.py` phrase matching and scoring. `build.py` assembles threads.
  - `export.py` all six export formats. `stats.py`. `prompts.py`. `cli.py`.
  - `defaults/signals.yaml`, `defaults/signals.nl.yaml` packaged phrase lists.
- `tests/` 86 tests, no network. `tests/conftest.py` has `FakeArcticShift`, an in-process
  stand-in that replays responses recorded from the real API (`tests/fixtures/`).
- Local data in the project folder (git-ignored): `config.yaml` (salt), `reddit_miner.db`,
  `signals.yaml`, `exports/bookkeeping/` from the live run of 2026-11-16 (283 posts,
  1,698 comments, 74 threads).

## How to run

```
.venv\Scripts\activate
python -m pytest
reddit-miner fetch r/Bookkeeping --days 30
reddit-miner build r/Bookkeeping
reddit-miner export r/Bookkeeping
```

The venv is Python 3.12.13, created with `uv venv --python 3.12 .venv` and
`uv pip install --python .venv/Scripts/python.exe -e ".[dev]"`.

## Decisions made (where the spec was silent)

- `--days N` = N x 24 hours ending now (UTC). `--until` includes that whole day.
- Count endpoint: `/api/time_series` with `key=r/<sub>/posts/count`, `precision=day`.
- The API's `after`/`before` are exclusive. Pagination asks for `after=cursor-1` and filters
  the rows already seen, so nothing sharing a timestamp is lost. A thread's first comments
  page sends no `after` (the API rejects `after=0`).
- The API sometimes answers HTTP 422 "Timeout. Maybe slow down a bit"; the client retries it.
- `top-posts` ranks by `score + num_comments`. Every post is stored; only posts whose
  comments were fetched (`comments_fetched_at`) become threads.
- Removed posts: any `removed_by_category` means the body is treated as deleted.
  `fetch --keep-mod-removed` (default off) stores the text for `moderator` and
  `automod_filtered` removals when the archive still has it; build uses it only if comments
  survive, and marks the thread with `removed_by`.
- Bot comments are dropped with the replies under them. A duplicate comment = same author,
  same text (unknown authors: same thread, same text). Duplicate posts keep the most discussed.
- Build scrubs `u/Name` and `/u/Name` to `u/[user]` in titles, bodies and comments. The raw
  `posts`/`comments` tables still hold the text as archived.
- Author hash is `u_` + 6 hex characters, as in the spec example.
- Tokens are estimated as characters / 4 (no tiktoken). `export --top` defaults to 100.
- Data folder = current directory, or `REDDIT_MINER_HOME`.
- `signals.yaml` in the data folder is a user-editable copy of the packaged defaults and is
  git-ignored, like the other local data.

## Known limits

- Not verified live: `--comments all`, the over-2-hours stop on a real huge subreddit, a
  full-size monthly dump, `--lang nl` on real Dutch data.
- Brand candidates are noisy (acronyms such as CPA, AP). Labelled low confidence.
- r/Bookkeeping: about 83% of posts are removed in the archive, so few posts become threads.

## What is left

Phase 2, in this order (spec section "Web UI"):
1. Backend: FastAPI on 127.0.0.1, jobs table and worker, SSE progress, thin routes over the
   engine. Prove with tests.
2. UI: React + Vite + TypeScript + Tailwind, six screens, built to static files that FastAPI
   serves. `reddit-miner ui` and `start.bat`.
3. Proof: Playwright tests (start a job, pause/resume, date presets) and screenshots of every
   screen with real r/Bookkeeping data.
