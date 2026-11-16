# reddit-miner

Turn a subreddit's history into research files you can paste or upload into an LLM
(Claude or similar) to analyse complaints, workarounds and product opportunities.

Free and local. No Reddit login, no API key. Data comes from the community
[Arctic Shift](https://github.com/ArthurHeitmann/arctic_shift) archive (not from reddit.com),
or from offline `.zst` dumps. Everything is stored in one SQLite file plus an `exports/` folder.

Status: Phase 1 (engine + CLI). The web UI is Phase 2 and is not built yet.

## Install

Needs Python 3.12.

```
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -e ".[dev]"
.venv\Scripts\activate
```

(Without uv: `py -3.12 -m venv .venv`, activate it, then `pip install -e ".[dev]"`.)

## Use

```
reddit-miner fetch r/Bookkeeping --days 30
reddit-miner build r/Bookkeeping
reddit-miner export r/Bookkeeping
reddit-miner stats r/Bookkeeping
```

Then open `exports/bookkeeping/research_pack/PROMPTS.md`, upload a file from
`exports/bookkeeping/chunks/` to your LLM and paste a prompt. Start with lens 1 and 2.

## Commands

| Command | What it does |
|---|---|
| `fetch r/<sub> (--days N \| --since YYYY-MM-DD [--until YYYY-MM-DD])` | Download posts, then comments. Options: `--min-post-score N`, `--max-posts N` (default 2000), `--comments top-posts\|all` (default `top-posts`), `--yes`, `--keep-mod-removed`. |
| `ingest-dump <path> --subreddit <sub>` | Load Arctic Shift / Watchful1 `.zst` dumps (a file or a folder), streaming. |
| `build r/<sub> [--lang nl]` | Clean, rebuild comment trees, score threads. |
| `export r/<sub> [--min-score N] [--top N]` | Write all export files. `--top` (default 100) sets how many threads go into `threads_md/` and `chunks/`. |
| `stats r/<sub>` | Counts, date coverage, % removed/deleted, top phrases, domains, money, brands, title openers. |

### How fetch behaves

- `--days 15` means the 15 x 24 hours ending now (UTC). `--until` includes that whole day.
- Before downloading it asks the archive how many posts and comments are in the window and
  prints an estimated run time. Over 2 hours it stops and asks for `--yes` or a tighter filter.
- `--comments top-posts` stores every post, then downloads comments only for the top
  `--max-posts` posts (ranked by upvotes + comment count). Only those become threads.
  `--comments all` downloads every comment in the window and must be asked for explicitly.
- `--min-post-score` limits which posts get comments (and so become threads).
- Polite by default: 1 request/sec, retries with exponential backoff.
- Resumable: a checkpoint is saved after every page. If a run crashes or you press Ctrl+C,
  run the same command again and it continues where it stopped. Re-running is safe (upsert by id).
- It ends with a coverage report: first and last post stored, posts per day, and warnings for
  days with suspiciously few posts. The archive can lag 1 to 3 days, and upvote/comment
  counts for posts younger than about 36 hours are not final.

### What build does

- Drops AutoModerator and known bots (with the replies to them), empty comments and exact
  duplicates (same author, same text).
- Deleted or removed text is never stored. A deleted comment with surviving replies stays as a
  `[deleted parent]` placeholder; without replies it is dropped. A post whose body is gone keeps
  its title and comments and shows `[deleted]`. Posts flagged as removed by moderators, Reddit
  or automod filters are treated as deleted even if the archive still has their text, unless
  you fetched with `--keep-mod-removed` (moderator/automod removals with surviving comments).
- Rebuilds each comment tree from `parent_id` with depth. Text is kept as written; only
  whitespace is normalised and typed mentions (`u/SomeName`) become `u/[user]`.
- Scores each thread: signal phrase hits (post hits count double, capped per category) +
  log10 of upvotes + log10 of comment count, +10% to +20% when the OP replied 2 or more times,
  -40% for `promo_suspect` threads (which are kept, never deleted). The full breakdown is stored
  with every thread. Phrase matching is only a cheap pre-filter; the LLM does the analysis.
- Extracts linked domains, money mentions and brand candidates per thread. Brand candidates
  are a heuristic (capitalised phrases seen in 3+ threads) and are low confidence.

## Files

In the folder you run it from (or `REDDIT_MINER_HOME` if set):

| File | Purpose |
|---|---|
| `config.yaml` | Created on first run: author-hash salt, `rate_limit_per_sec`, `max_retries`, `chunk_tokens` (default 25000), bot list. |
| `signals.yaml`, `signals.nl.yaml` | The seven phrase lists (English, Dutch). Edit freely, then run `build` again. |
| `reddit_miner.db` | SQLite: `posts`, `comments`, `fetch_state`, `threads`, and FTS5 index `threads_fts`. |
| `exports/<sub>/threads.jsonl` | One thread per line with score breakdown, signals and the comment tree. |
| `exports/<sub>/threads_md/<id>.md` | One readable Markdown file per top thread. |
| `exports/<sub>/chunks/chunk_001.md ...` | Top threads packed into files of at most `chunk_tokens` tokens (estimated as characters / 4). |
| `exports/<sub>/pain_candidates.csv` | Threads with at least one pain signal: id, url, title, score, signals, comment count, snippet. |
| `exports/<sub>/research_pack/PROMPTS.md` | Ready-to-paste prompts for the five research lenses. |
| `exports/<sub>/stats.json` | The same numbers `stats` prints. |

## Privacy

Author names are never stored. Each author becomes a salted hash such as `u_ab12cd`; the salt
is in `config.yaml`. Keep that file private, and do not change the salt for an existing
database (hashes would no longer match). `u/Name` mentions are scrubbed at build; a name
typed as plain words inside a comment is still there.

## Limits worth knowing

- The Arctic Shift API is a free community service with no uptime guarantee. It sometimes
  answers "Timeout"; the client retries, and a failed run can always be resumed.
- With `--comments all`, comments are selected by their own date, so replies written after
  `--until` are not included.
- Very large subreddits: use the default `top-posts` mode, or ingest the monthly dumps.

## Tests

```
python -m pytest
```

The suite never touches the network. It uses API responses recorded once from the real
service (author names replaced with placeholders) and a tiny sample `.zst` dump.
