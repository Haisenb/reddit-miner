# Task: build `reddit-miner`, a free local app (engine + CLI + clean local web UI) that turns a subreddit's history into LLM-ready research files

You are building a reliable Python app in three phases. Work autonomously, prove each phase works before starting the next, and stay inside the scope below. Do not add features that are not listed. Keep the README under 120 lines.

- Phase 1: engine + CLI (everything up to "Tests and proof").
- Phase 2: local web UI on top of the same engine (section "Web UI").
- Phase 3 (optional, only if phases 1 and 2 pass): Windows packaging.

## Goal
Given a subreddit name and a date range, download its posts and comments, clean them, find the pain-point threads, and export them in formats I can paste or upload into an LLM (Claude or similar) to analyze complaints, workarounds, and product opportunities.

## Hard constraints
- Python 3.12. Dependencies: `httpx`, `pyyaml`, `typer`, `pytest`, `zstandard` (for dump ingestion), `tiktoken` or a simple chars/4 token estimate. Nothing paid. No Reddit login. No OAuth.
- Do NOT scrape reddit.com directly (unauthenticated .json access is blocked). Data source is the community Arctic Shift archive API (base URL https://arctic-shift.photon-reddit.com, no key) as primary. Before coding the client, read the current API docs at github.com/ArthurHeitmann/arctic_shift and use the real parameter names; do not trust memory.
- Secondary source: offline ingestion of Arctic Shift / Watchful1 monthly `.zst` NDJSON dumps from a local folder (`reddit-miner ingest-dump <path> --subreddit X`).
- The API has no uptime guarantee. So: polite rate limiting (configurable, default 1 request/sec), retries with exponential backoff, and resumable checkpoints so a crashed run continues where it stopped.
- Store raw author names nowhere. Replace authors with a stable salted hash (`u_ab12cd`). The salt lives in a local config file.
- Everything is local: SQLite file + exports folder.

## CLI (exactly these commands)
1. `fetch r/<sub> (--days N | --since YYYY-MM-DD [--until YYYY-MM-DD]) [--min-post-score N] [--max-posts N] [--comments all|top-posts]`: paginate posts then comments by `created_utc` windows (sorted ascending, max page size), write to SQLite, update `fetch_state` after each page. Idempotent (upsert by id). `--days 15` means the last 15 full days up to now (UTC); it is converted to since/until and stored in `fetch_state`. Default `--comments top-posts` (see "Large subreddits").
2. `ingest-dump <path> --subreddit <sub>`: same schema, from `.zst` dumps, streaming (never load a whole dump in memory).
3. `build r/<sub>`: clean + score + assemble threads (see below).
4. `export r/<sub> [--min-score N] [--top N]`: write all export formats.
5. `stats r/<sub>`: counts, date coverage, % removed/deleted, top signal phrases.

## Large subreddits (for example r/AskReddit)
Huge subreddits produce far too many comments to download in full at 1 request/sec. So:
- Before downloading, call the API's count endpoints for the window and print the estimated posts and comments plus the estimated run time. If the estimate is over 2 hours, stop and ask for `--yes` or a tighter filter.
- Default strategy `--comments top-posts`: fetch all posts in the window, keep only the top `--max-posts` (default 2,000) by score and comment count, then fetch the full comment tree only for those posts. `--comments all` must be explicit.
- After every `fetch`, print a coverage report: first and last post timestamp actually stored, posts per day, and any days with suspiciously few posts. The archive can lag for the most recent days, so warn when the last 1 to 3 days look incomplete instead of silently presenting partial data.
- Also run `stats` for r/AskReddit-style subs to show which question types dominate (the `title` prefix such as "What is", "Which", "What's something").

## Storage (SQLite, with FTS5 on text)
Tables: `posts`, `comments`, `fetch_state`, `threads` (assembled). Keep original `id`, `parent_id`, `link_id`, `created_utc`, `score`, `flair`, `permalink`.

## Cleaning rules
- Drop AutoModerator and known bots, empty comments, exact duplicates.
- `[deleted]` / `[removed]` content: never store, index, export or show the deleted text itself. If the node has no surviving children, drop it. If it has surviving children, keep it as a placeholder node `[deleted parent]` (no text, no author) so the reply chain stays intact. If a post's body is deleted but the title and comments survive, keep the title and comments and mark the body `[deleted]`.
- Rebuild each thread's comment tree from `parent_id` / `link_id`. Keep depth.
- Count `op_reply_count`: how many comments in the thread have the same author hash as the post's author. Threads with `op_reply_count >= 2` get a capped score boost (at most +20% of the thread's base score), because an OP who explains why suggestions failed is high-value evidence. Export `op_reply_count` on every thread.
- Extract `domains`: the outbound link domains in the post and comments (strip `www.`, tracking parameters, and reddit.com / redd.it / imgur-style hosting links). Extract `money_mentions`: currency amounts with their text context, supporting `$50`, `€100`, `€1.234,56`, `50 euro`, `£20/month`. Extract `brand_candidates`: capitalised multi-letter phrases that appear in at least 3 different threads, clearly labelled heuristic and low confidence. Store all three per thread and aggregate them in `stats.json` and `stats` (top 20 domains, top money amounts, top brand candidates).
- Keep original text. Only normalise whitespace; do not summarize or rewrite.

## Pain-signal scoring (config in `signals.yaml`, user-editable)
Seven lists with sensible English defaults, written to work for any market (physical products, content, services or software), not only tech:
- `complaint` ("so tired of", "frustrating", "waste of time", "nightmare")
- `wish` ("wish there was", "is there a tool", "is there an app", "alternative to")
- `workaround` ("I use a spreadsheet", "manually", "copy paste")
- `willingness_to_pay` ("I'd pay", "worth paying", "take my money")
- `emotional_trigger` (fear, embarrassment, burnout, desperation: "makes me feel", "embarrassed to", "overwhelmed by", "giving up on", "anxious about", "can't figure out why", "am I the only one")
- `switching_intent` (leaving a brand, habit or tool: "canceling my", "switched from", "moving away from", "used to love", "went downhill", "looking to replace", "no longer worth")
- `noise_filter` (negative signals: "[hiring]", "my new app", "check out my", "affiliate", "giveaway"). Threads matching it are tagged `promo_suspect` and get a score penalty, but are NOT deleted and stay visible/filterable.
A thread's score combines signal hits in post + comments, upvotes (log scale), comment count, and an OP-engagement boost (see build rules). Store which signals matched and the score breakdown, so every score is explainable. Phrase matching is a cheap pre-filter, not the analysis; the LLM does the real analysis later. Also support a `--lang nl` option that loads a Dutch signals file.

## Exports (to `exports/<sub>/`)
1. `threads.jsonl`: one thread per line: id, url, title, body, flair, score, score_breakdown, num_comments, created, matched_signals, promo_suspect, op_reply_count, domains, money_mentions, brand_candidates, and `comments[]` (hashed author, depth, score, text; deleted parents appear as `[deleted parent]` placeholders).
2. `threads_md/<id>.md`: one readable Markdown file per top thread: title, link, metadata, post body, then comments indented by depth.
3. `chunks/chunk_001.md ...`: top threads packed into files of about 25,000 tokens each (configurable), each starting with a short header saying what the file contains, so they fit an LLM context window.
4. `pain_candidates.csv`: id, url, title, score, matched signals, comment count, one-line snippet.
5. `research_pack/PROMPTS.md`: ready-to-paste prompts for five lenses, written to work for any market:
   (1) Pain and recurring frustrations: cluster what is broken and how often each theme appears, with counts.
   (2) Workarounds, habits and competitor failures: how people cope today, and which existing tools or brands they dislike and why.
   (3) Psychological and emotional profile of the community: fears, status wishes, limiting beliefs, and the exact language and slang used (useful for copywriting). Every claim needs 2 or more short quoted examples with thread URLs and a count; separate "what people said" from "what you infer". Describe the community in aggregate only; never profile or single out individuals.
   (4) Willingness to pay and pricing anchors: every mention of money, budgets, subscriptions or time wasted, with exact URLs.
   (5) Opportunity matrix: propose exactly one micro-SaaS or automation idea, one information-product, content or community idea, and one service, agency or e-commerce idea, each backed strictly by thread citations, with the main risk for each.
   Every prompt must tell the LLM to cite thread URLs for every claim and to say "not enough evidence" instead of guessing. `PROMPTS.md` also includes a short note on which lens to run first for a new market (start with 1 and 2).
6. `stats.json`: counts, coverage, top signal phrases, top 20 linked domains, top money amounts, top brand candidates, and the share of `promo_suspect` threads.

## Web UI (Phase 2; I use Windows and want it to feel like a normal desktop program)
Architecture: the UI is a thin layer. All logic stays in the engine. FastAPI backend bound to 127.0.0.1 only (no telemetry, no external calls except the Arctic Shift API). Frontend: React + Vite + TypeScript + Tailwind, built to static files and served by FastAPI, so no Node is needed at runtime. Launch with `reddit-miner ui` (opens the browser) and a `start.bat` for double-click on Windows.

Reliability rules:
- Fetch/build/export run as background jobs in a separate worker, with state in SQLite. Closing or refreshing the browser never stops or corrupts a job. After a crash or restart, unfinished jobs show as "Paused" and can be resumed with one click.
- The UI streams progress (SSE or polling) and never freezes. Every error shows a plain-language message plus a "Show details" expander, never a raw stack trace.

Screens (left sidebar navigation):
1. **Projects / New project:** subreddit field with validation, date presets as chips (Last 7 days, 15 days, 30 days, 90 days, Custom range with date pickers), comment mode (Top posts only / All comments), min score, max posts. An **Estimate** button shows expected posts, comments and run time before starting. **Start** begins the run.
2. **Run view:** progress bar, pages fetched, posts and comments stored, ETA, Pause / Resume / Cancel, collapsible log, and a per-day coverage bar chart that highlights days with suspiciously low data with a clear warning.
3. **Threads:** table with sorting, filters (signal type, score, flair, date) and full-text search (FTS5). Clicking a row opens a reader panel with the post and the comment tree, matched phrases highlighted. Checkboxes to select threads into a "research pack".
4. **Signals:** edit the four phrase lists and the language, with a "test on a sample" box.
5. **Export:** one button per export format, "Open exports folder", and a "Copy for LLM" button that copies the next chunk plus the chosen prompt template to the clipboard. Show chunk sizes in estimated tokens.
6. **Settings:** rate limit, data folder, language, author-hash salt (view/regenerate with warning).

Design direction (important: do not produce the generic purple-on-black AI look):
- Calm, utilitarian, light theme by default with a dark theme toggle. Neutral warm greys plus one accent colour. Inter or the system font stack. Generous spacing, clear hierarchy, 8px grid, subtle borders instead of heavy shadows. No gradients, no emoji, no decorative icons beyond a consistent line-icon set.
- Every screen has a useful empty state and a loading state. Keyboard accessible, visible focus rings, labels on all inputs.
- No stray debug text ("false", "undefined", "null") anywhere. Check this explicitly.

Phase 2 proof: use Playwright to open each screen with sample data and save screenshots; look at them yourself, fix layout problems, and show me the final screenshots. Add UI tests for starting a job, pausing/resuming, and the date-preset to date-range conversion.

Phase 3 (optional): package for Windows as a single double-click app (PyInstaller + pywebview window, or the plain launcher if that fails). State clearly what you could and could not test on Windows. Do not claim it works without running it.

## Tests and proof (required)
- `pytest` with recorded API fixtures and a tiny sample `.zst` dump; the test suite must not touch the network.
- Test the tree rebuild, author hashing, resume after interruption, dedupe, chunk size limits, the `--days` to date-window conversion, and the top-posts comment strategy.
- Then run it for real once on a small active subreddit for a one-month window, and show me: the `stats` output, the first thread of `threads_md`, and the first 10 rows of `pain_candidates.csv`. If the live API fails, say so plainly and prove the offline path instead. Do not claim success without showing the output.

## Final answer format
Reply with: what was built, how to run it (5 commands max), what you verified, and what you could not verify. Do not describe the code line by line.
