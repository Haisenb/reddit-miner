# reddit-miner

Turn a subreddit's history into research files you can paste or upload into an LLM
(Claude or similar) to analyse complaints, workarounds and product opportunities.

Free and local. No Reddit login, no API key. Data comes from the community
[Arctic Shift](https://github.com/ArthurHeitmann/arctic_shift) archive (not from reddit.com),
or from offline `.zst` dumps. Everything is stored in one SQLite file plus an `exports/` folder.
Requirements are in `SPEC.md`, working notes in `HANDOFF.md`.

## Install

Needs Python 3.12 (without uv: `py -3.12 -m venv .venv`, then `pip install -e ".[dev]"`).
Node is not needed; the UI is already built into the package.

```
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -e ".[dev]"
```

## Use the web UI

Double-click `start.bat`, or run `.venv\Scripts\reddit-miner ui`. It opens in your browser at
`http://127.0.0.1:8765` and is reachable from this computer only.

| Screen | What you do there |
|---|---|
| Projects | Enter a subreddit, pick a date range (7/15/30/90 days or custom), Estimate, Start. |
| Run | Progress, pause/resume/cancel, log, posts-per-day chart with warnings, removed share. |
| Threads | Sort, filter, full-text search, read a thread, tick threads into a research pack. |
| Signals | Edit the phrase lists and language, test them on a sample text. |
| Export | Compact option with a size preview, one button per format, "Copy for LLM". |
| Settings | Requests per second, data folder, language, author-hash salt. |

Runs happen in the background. Closing or reloading the browser does not stop them; if the
program itself stops, unfinished runs come back as Paused and continue with Resume. Only one
reddit-miner can use a data folder at a time; a second start is refused with a message.

## Use the command line

```
reddit-miner fetch r/Bookkeeping --days 30
reddit-miner build r/Bookkeeping
reddit-miner export r/Bookkeeping
reddit-miner stats r/Bookkeeping
```

| Command | What it does |
|---|---|
| `fetch r/<sub> (--days N \| --since YYYY-MM-DD [--until YYYY-MM-DD])` | Download posts, then comments. Options: `--min-post-score N`, `--max-posts N` (default 2000), `--comments top-posts\|all`, `--max-comments-per-post N` (default 1000), `--yes`, `--keep-mod-removed`. |
| `ingest-dump <path> --subreddit <sub>` | Load Arctic Shift / Watchful1 `.zst` dumps (a file or a folder), streaming. |
| `build r/<sub> [--lang nl]` | Clean, rebuild comment trees, score threads. |
| `export r/<sub> [--min-score N] [--top N] [--compact N]` | Write all export files (`--top`, default 100, is for `threads_md/` and `chunks/`). |
| `stats r/<sub>` | Counts, coverage, % removed, top phrases, domains, money, brands, title openers. |
| `ui [--port N] [--no-browser]` | Start the web UI. |

## How it behaves

- `--days 15` means the 15 x 24 hours ending now (UTC). `--until` includes that whole day.
- Before downloading, it asks the archive how big the window is and shows an estimated run
  time. Over 2 hours it stops and asks for confirmation (`--yes`) or a tighter filter.
- `top-posts` (default) stores every post, then downloads comments only for the top
  `--max-posts` posts by upvotes + comment count, at most `--max-comments-per-post` each (the
  earliest ones; 0 = no limit). Only those become threads. `all` downloads every comment.
- The first time estimate is an upper limit. Once the posts are in, it is rebuilt from each
  post's real comment count and the measured speed, and updated as the run goes.
- Compact export (`--compact 40`, or the checkbox): per thread the post, the top N comments by
  score, the OP's replies and comments that matched a signal phrase; a dropped parent shows
  as `[parent omitted]` and each thread says "Showing 40 of 4,906 comments". It applies to
  `threads.jsonl`, `threads_md/` and `chunks/`, and is on by default above 20,000 comments.
- Polite and resumable: 1 request/sec, retries, a checkpoint after every page. After a
  crash or Ctrl+C, run the same command again and it continues. Re-running is safe.
- Every fetch ends with a coverage report and warns about days with suspiciously few posts.
  The archive can lag 1 to 3 days; counts for posts younger than ~36 hours are not final.
- Cleaning: bots (with the replies to them), empty comments and exact duplicates are dropped.
  Whitespace is normalised and `u/Name` mentions become `u/[user]`; nothing else is rewritten.
- Deleted or removed text is never stored. A deleted comment with surviving replies stays as
  a `[deleted parent]` placeholder. A post whose body is gone keeps its title and comments.
  Posts flagged as removed count as deleted even if the archive still has the text, unless
  you fetched with `--keep-mod-removed` (moderator/automod removals with surviving comments).
- Score = signal phrase hits (post hits count double, capped per category) + log10 upvotes
  + log10 comments, +10% to +20% when the OP replied twice or more, -40% for `promo_suspect`
  threads (kept, never deleted). The breakdown is stored with every thread. Phrase matching
  is a cheap pre-filter; the LLM does the analysis.
- Brand candidates are a heuristic (capitalised phrases in 3+ threads): low confidence.

## Windows program without Python

`packaging\build.bat` builds `dist\reddit-miner\` with PyInstaller. Copy that folder to any
Windows PC and double-click `reddit-miner.exe`; its data goes to `Documents\reddit-miner`.

## Files

In the folder you start it from (or `REDDIT_MINER_HOME`, or the folder chosen in Settings):

| File | Purpose |
|---|---|
| `config.yaml` | Salt, `rate_limit_per_sec`, `max_retries`, `chunk_tokens` (25000), language, bots. |
| `signals.yaml`, `signals.nl.yaml` | The seven phrase lists (English, Dutch). Edit, then build again. |
| `reddit_miner.db` | SQLite: posts, comments, fetch_state, threads (+ FTS5 index), jobs. |
| `exports/<sub>/threads.jsonl` | One thread per line with score breakdown, signals, comment tree. |
| `exports/<sub>/threads_md/<id>.md` | One readable Markdown file per top thread. |
| `exports/<sub>/chunks/chunk_001.md ...` | Top threads in files of at most `chunk_tokens` tokens (characters / 4). |
| `exports/<sub>/pain_candidates.csv` | Threads with a pain signal: id, url, title, score, signals, comments, snippet. |
| `exports/<sub>/research_pack/PROMPTS.md` | Ready-to-paste prompts for the five research lenses. |
| `exports/<sub>/stats.json` | The same numbers `stats` prints. |

## Privacy

Author names are never stored: each becomes a salted hash such as `u_ab12cd`. The salt is in
`config.yaml`; keep it private and do not change it for an existing database. A name typed as
plain words inside a comment is still there. The UI makes no outside calls except to the
Arctic Shift archive, and has no telemetry.

## Tests and rebuilding the UI

`python -m pytest` runs the engine, backend and browser tests without touching the network
(the browser tests use an installed Edge and are skipped when Playwright is missing).
`cd frontend && npm install && npm run build` rebuilds the UI into `src/reddit_miner/web/`.
