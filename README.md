# reddit-miner

Two local research tools in one program:
- **Subreddit mode** turns a subreddit's history into files you paste into an LLM to analyse
  complaints, workarounds and product opportunities. Free, no login, no API key.
- **Thread mode** has an AI read one post and every comment, then answers your question in a
  report where each claim links to the comments behind it. Needs an AI provider API key.

Data comes from the [Arctic Shift](https://github.com/ArthurHeitmann/arctic_shift) archive
(not reddit.com) or offline `.zst` dumps, into one SQLite file plus `exports/`. Requirements:
`SPEC.md`, `SPEC_THREAD_MODE.md`; working notes: `HANDOFF.md`.

Built with Python (FastAPI, SQLite + FTS5, Typer) and a React + TypeScript UI. Everything runs on
your computer; the 300+ tests need no network and no API key. Windows is the supported platform
(API keys use Windows Credential Manager, the installer is Windows-only).

![Threads screen: a subreddit's threads ranked by pain score](docs/screenshots/07-threads-table.png)

<details>
<summary>More screenshots</summary>

![Thread mode report: an answer where every claim links to the comments behind it](docs/screenshots/thread/5-4-report-light.png)
![Thread mode report, dark theme](docs/screenshots/thread/5-4-report-dark.png)
![Download progress with coverage and removed share](docs/screenshots/05-run-finished.png)

</details>

## Install and start

**On any Windows 10/11 PC (no Python needed):** download `RedditMiner-Setup-0.1.0.exe` from the
[latest release](https://github.com/Haisenb/reddit-miner/releases/latest), run it, approve the
administrator prompt and click through the wizard. It installs to Program Files with a Start
menu entry and an optional desktop shortcut. Start "Reddit Miner": it opens in your browser and
shows a teal "R" icon by the clock (maybe under the ^ arrow). Click the icon to open the UI
again, right-click it for "Open data folder" and "Quit". Each Windows user's data lives in their
own `Documents\reddit-miner`. Uninstall from Settings > Apps; your data folder is kept. The
installer is not code-signed, so Windows SmartScreen may say "Windows protected your PC": click
"More info", then "Run anyway".

**From source** (for development): needs Python 3.12 (without uv: `py -3.12 -m venv .venv`, then `pip install -e ".[dev]"`).

```
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -e ".[dev]"
```

Double-click `start.bat` or run `.venv\Scripts\reddit-miner ui`: the UI opens at
`http://127.0.0.1:8765`, reachable from this computer only. One reddit-miner per data folder.

| Screen | What you do there |
|---|---|
| Projects | Enter a subreddit, pick a date range (7/15/30/90 days or custom), Estimate, Start. |
| Run | Progress, pause/resume/cancel, log, posts-per-day chart with warnings, removed share. |
| Threads | Sort, filter, search, read a thread, tick it into a research pack, "Analyze with AI". |
| Signals | Edit the phrase lists and language, test them on a sample text. |
| Export | Compact option with a size preview, one button per format, "Copy for LLM". |
| Thread | Paste a post address: fetch, scan, choose a goal, run, read the report, history. |
| Settings | Requests per second, data folder, language, salt, and the AI provider. |

Jobs run in the background: closing the browser does not stop them, and after a restart
unfinished jobs show as Paused and continue with Resume.

## Command line

| Command | What it does |
|---|---|
| `fetch r/<sub> (--days N \| --since YYYY-MM-DD [--until ...])` | Download posts, then comments. `--min-post-score N`, `--max-posts N` (2000), `--comments top-posts\|all`, `--max-comments-per-post N` (1000), `--yes`, `--keep-mod-removed`. |
| `ingest-dump <path> --subreddit <sub>` | Load `.zst` dumps (a file or a folder), streaming. |
| `build r/<sub> [--lang nl]` | Clean, rebuild comment trees, score threads. |
| `export r/<sub> [--min-score N] [--top N] [--compact N]` | Write all export files (`--top` 100 for `threads_md/`, `chunks/`). |
| `stats r/<sub>` | Counts, coverage, % removed, top phrases, domains, money, brands, title openers. |
| `thread fetch <url>` | Download one post, its comments and images (`--max-comments-per-post`, 5000). |
| `thread scan <url> [--model ID] [--situation ...]` | AI summary and 2 to 5 options to choose from. |
| `thread analyze <url> [--option a \| --goal "..."] [--situation ...] [--budget 0.50] [--yes]` | Label every comment, write the report. |
| `thread report <analysis_id> [--format md\|json]` | Print a report. |
| `ai test [--slot scan]` | Send one tiny request to the configured AI provider. |
| `ui [--port N] [--no-browser]` | Start the web UI. |

## Subreddit mode

- `--days 15` = the 15 x 24 hours ending now (UTC). Before downloading it shows an estimate;
  over 2 hours it asks for `--yes` or a tighter filter.
- `top-posts` (default) stores every post but downloads comments only for the top posts by
  upvotes + comments, at most `--max-comments-per-post` each (the earliest; 0 = no limit).
- Polite and resumable: 1 request/sec, retries, a checkpoint after every page; run the same
  command again after a crash. Every fetch ends with a coverage report that flags thin days.
- Cleaning drops bots (with their replies), empty comments and exact duplicates; `u/Name`
  becomes `u/[user]`. Deleted text is never stored; a deleted comment with replies stays as
  `[deleted parent]`. Removed posts count as deleted unless fetched with `--keep-mod-removed`.
- Score = signal phrase hits + log10 upvotes + log10 comments, up to +20% when the OP replied
  twice or more, -40% for `promo_suspect`. The breakdown is stored; it is only a pre-filter.
- Compact export (`--compact 40`): per thread the top N comments, the OP's replies and signal
  matches ("Showing 40 of 4,906 comments"); on by default above 20,000 comments.

## Thread mode

1. In Settings, AI provider: choose OpenRouter, DeepSeek, Gemini or Custom (Ollama, LM Studio),
   save the API key (it goes to Windows Credential Manager), pick a model (OpenRouter's list
   is searchable, with prices) and optionally a vision model for posts with images. Enter
   prices for other providers; the budget cap needs them. Press Test connection.
2. On the Thread tab paste a post address and Fetch. Posts under ~3 days old may be incomplete.
3. Scan shows its cost first, then a summary, what the thread contains, options and a question.
   Pick an option (or Skip), add your situation if you like, then Analyze.
4. Every comment gets a label (batches run in parallel; you see the cost against the cap and
   can pause). At the cap the job pauses with the labels kept; raise it to continue.
5. The report: Answer, Stances, Outcomes & conditions, Arguments, Analytics, Raw labels.
   Click a comment id to read it in context. Change goal reuses every label: only the answer
   is paid for. Export writes `report.md`, `report.json`, `report_for_llm.md`, `labels.jsonl`
   and `thread.md` to `exports/<sub>/analyses/<post>_<analysis>/`.

The AI only labels comments and writes the answer; a program does every count. Ids and
quotes are checked (a quote must be an exact piece of its comment). Labels and image
descriptions are cached, so nothing is paid for twice.

## Files

In the folder you start it from (or `REDDIT_MINER_HOME`, or the folder chosen in Settings):

| File | Purpose |
|---|---|
| `config.yaml` | Salt, rate limit, retries, `chunk_tokens`, language, bots, AI settings (no keys). |
| `signals.yaml`, `signals.nl.yaml` | The seven phrase lists (English, Dutch). |
| `reddit_miner.db` | SQLite: posts, comments, threads (+ FTS5), jobs, analyses, label cache. |
| `exports/<sub>/` | `threads.jsonl`, `threads_md/`, `chunks/`, `pain_candidates.csv`, `research_pack/PROMPTS.md`, `stats.json`. |
| `exports/<sub>/analyses/` | Thread mode: `<post>/thread.md` and `media/`, and one folder per analysis. |

## Privacy

Author names are never stored: each becomes a salted hash such as `u_ab12cd` (the salt is in
`config.yaml`; keep it). Subreddit mode only contacts the Arctic Shift archive. Thread mode also
sends the post, the comment text and hashed authors (never usernames) to the AI provider you
chose; the sidebar says which. API keys live only in Windows Credential Manager. No telemetry.

Reddit content belongs to its authors and to Reddit. This tool is for personal research: respect
Reddit's terms and the Arctic Shift archive's usage notes, and do not republish raw comment text
or try to identify people. Thread mode sends comment text to the AI provider you choose, under
that provider's terms and prices; the budget cap in the app is an estimate, not a guarantee.

## Windows program, tests, UI

`packaging\build.bat` builds `dist\reddit-miner\` (PyInstaller) and from it the installer
`dist\RedditMiner-Setup-<version>.exe` (Inno Setup 6: `winget install JRSoftware.InnoSetup`;
packaging tools: `uv pip install --python .venv/Scripts/python.exe -e ".[package]"`). The
program folder holds `Reddit Miner.exe` (no console, tray icon) and `reddit-miner-cli.exe`, the
command line tool (`reddit-miner-cli.exe stats r/Bookkeeping`). `python -m pytest` runs every
test without network access or real API keys. `cd frontend && npm run build` rebuilds the UI.

## License

[MIT](LICENSE).
