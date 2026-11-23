"""Command line interface: fetch, ingest-dump, build, export, stats, thread."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import typer

from . import db
from .api import ApiError, ArcticShiftClient
from .build import build as run_build
from .config import load_config, parse_subreddit
from .dump import ingest_dump as run_ingest
from .export import run_export
from .fetch import FetchStopped, run_fetch
from .stats import compute_stats, format_stats
from .thread_url import ThreadUrlError

app = typer.Typer(add_completion=False, no_args_is_help=True,
                  help="Turn a subreddit's history into LLM-ready research files.")


def _fail(message: str) -> typer.Exit:
    typer.echo(f"Error: {message}", err=True)
    return typer.Exit(code=1)


def _sub(value: str) -> str:
    try:
        return parse_subreddit(value)
    except ValueError as exc:
        raise _fail(str(exc)) from None


@app.command()
def fetch(
    subreddit: str = typer.Argument(..., help="Subreddit, e.g. r/Bookkeeping"),
    days: Optional[int] = typer.Option(None, "--days", help="The last N full days up to now (UTC)."),
    since: Optional[str] = typer.Option(None, "--since", help="Start date YYYY-MM-DD (UTC)."),
    until: Optional[str] = typer.Option(None, "--until",
                                        help="End date YYYY-MM-DD, inclusive (default: now)."),
    min_post_score: Optional[int] = typer.Option(
        None, "--min-post-score", help="Only fetch comments for posts with at least this score."),
    max_posts: int = typer.Option(
        2000, "--max-posts", help="With --comments top-posts: how many top posts get comments."),
    comments: str = typer.Option(
        "top-posts", "--comments",
        help="top-posts: comments for the top posts only. all: every comment in the window."),
    yes: bool = typer.Option(False, "--yes", help="Go ahead even if the estimate is over 2 hours."),
    max_comments_per_post: int = typer.Option(
        1000, "--max-comments-per-post",
        help="With --comments top-posts: download at most this many comments per post "
             "(the earliest ones). 0 = no limit."),
    keep_mod_removed: bool = typer.Option(
        False, "--keep-mod-removed",
        help="Keep the text of posts removed by moderators when the archive still has it. "
             "It is only used for threads that still have surviving comments."),
) -> None:
    """Download posts and comments from the Arctic Shift archive (resumable)."""
    sub = _sub(subreddit)
    if (days is None) == (since is None):
        raise _fail("give either --days N or --since YYYY-MM-DD (not both)")
    if until and since is None:
        raise _fail("--until can only be used together with --since")
    if comments not in ("all", "top-posts"):
        raise _fail("--comments must be 'all' or 'top-posts'")
    if max_posts < 1:
        raise _fail("--max-posts must be at least 1")
    cfg = load_config()
    conn = db.connect(cfg.db_path)
    client = ArcticShiftClient(cfg)
    try:
        run_fetch(conn, cfg, client, sub, days=days, since=since, until=until,
                  min_post_score=min_post_score, max_posts=max_posts, comments_mode=comments,
                  yes=yes, echo=typer.echo, keep_mod_removed=keep_mod_removed,
                  max_comments_per_post=max(max_comments_per_post, 0))
    except FetchStopped as exc:
        typer.echo(str(exc))
        raise typer.Exit(code=2) from None
    except ValueError as exc:
        raise _fail(str(exc)) from None
    except ApiError as exc:
        conn.rollback()
        raise _fail(f"{exc}\nProgress is saved. Run the same command again to resume.") from None
    except KeyboardInterrupt:
        conn.rollback()
        raise _fail("Interrupted. Progress is saved; run the same command again to resume.") \
            from None
    finally:
        client.close()
        conn.close()
    typer.echo(f"\nDone. Next: reddit-miner build r/{sub}")


@app.command("ingest-dump")
def ingest_dump(
    path: Path = typer.Argument(..., help="A .zst dump file or a folder containing them."),
    subreddit: str = typer.Option(..., "--subreddit", help="Subreddit to keep, e.g. Bookkeeping"),
) -> None:
    """Load posts and comments from Arctic Shift / Watchful1 .zst dumps (offline, streaming)."""
    sub = _sub(subreddit)
    if not path.exists():
        raise _fail(f"{path} does not exist")
    cfg = load_config()
    conn = db.connect(cfg.db_path)
    try:
        totals = run_ingest(conn, cfg, path, sub, typer.echo)
    except FileNotFoundError as exc:
        raise _fail(str(exc)) from None
    finally:
        conn.close()
    typer.echo(f"Ingested {totals['posts']:,} posts and {totals['comments']:,} comments for "
               f"r/{sub} (scanned {totals['lines']:,} lines).")


@app.command()
def build(
    subreddit: str = typer.Argument(..., help="Subreddit, e.g. r/Bookkeeping"),
    lang: str = typer.Option("en", "--lang", help="Signals language: en (signals.yaml) or nl."),
) -> None:
    """Clean, rebuild comment trees and score threads."""
    sub = _sub(subreddit)
    cfg = load_config()
    conn = db.connect(cfg.db_path)
    try:
        run_build(conn, cfg, sub, lang.lower(), typer.echo)
    except ValueError as exc:
        raise _fail(str(exc)) from None
    finally:
        conn.close()


@app.command()
def export(
    subreddit: str = typer.Argument(..., help="Subreddit, e.g. r/Bookkeeping"),
    min_score: float = typer.Option(0.0, "--min-score", help="Only threads with at least this "
                                                             "pain score."),
    top: int = typer.Option(100, "--top", help="How many top threads go into threads_md/ and "
                                               "chunks/."),
    compact: Optional[int] = typer.Option(
        None, "--compact",
        help="Keep only the top N comments per thread, plus OP replies and comments that "
             "matched a signal phrase (try 40). 0 = full export. Default: 40 for projects "
             "with more than 20,000 comments, otherwise full."),
) -> None:
    """Write all export formats to exports/<sub>/."""
    sub = _sub(subreddit)
    cfg = load_config()
    conn = db.connect(cfg.db_path)
    try:
        if not conn.execute("SELECT 1 FROM threads WHERE subreddit=? LIMIT 1", (sub,)).fetchone():
            raise _fail(f"no threads for r/{sub} yet. Run: reddit-miner build r/{sub}")
        if compact is not None and compact < 0:
            raise _fail("--compact must be 0 or more")
        run_export(conn, cfg, sub, min_score, max(top, 1), typer.echo, compact=compact)
    finally:
        conn.close()


@app.command()
def stats(subreddit: str = typer.Argument(..., help="Subreddit, e.g. r/Bookkeeping")) -> None:
    """Show counts, date coverage, % removed/deleted and top signal phrases."""
    sub = _sub(subreddit)
    cfg = load_config()
    conn = db.connect(cfg.db_path)
    try:
        for line in format_stats(compute_stats(conn, sub)):
            typer.echo(line)
    finally:
        conn.close()


thread_app = typer.Typer(no_args_is_help=True,
                         help="Thread mode: one Reddit post and its comments.")
app.add_typer(thread_app, name="thread")


@thread_app.command("fetch")
def thread_fetch(
    url: str = typer.Argument(..., help="The address of one Reddit post."),
    max_comments_per_post: int = typer.Option(
        5000, "--max-comments-per-post",
        help="Download at most this many comments (the earliest ones). 0 = no limit."),
) -> None:
    """Download one post and its full comment tree from the Arctic Shift archive."""
    from . import fetch_thread
    from .fetch import fmt_ts
    from .thread_url import resolve

    try:
        ref = resolve(url)
    except ThreadUrlError as exc:
        raise _fail(str(exc)) from None
    cfg = load_config()
    conn = db.connect(cfg.db_path)
    client = ArcticShiftClient(cfg)
    try:
        info = fetch_thread.run(conn, cfg, client, ref.post_id,
                                max_comments=max(max_comments_per_post, 0), source_url=url,
                                echo=typer.echo)
        path = fetch_thread.write_thread_md(conn, cfg, ref.post_id)
    except fetch_thread.ThreadFetchError as exc:
        raise _fail(str(exc)) from None
    except ApiError as exc:
        conn.rollback()
        raise _fail(f"{exc}\nProgress is saved. Run the same command again to resume.") from None
    except KeyboardInterrupt:
        conn.rollback()
        raise _fail("Interrupted. Progress is saved; run the same command again to resume.") \
            from None
    finally:
        client.close()
        conn.close()
    p, s = info["post"], info["stats"]
    coverage = f" ({s['coverage_pct']:g}% of the archive's count)" \
        if s["coverage_pct"] is not None else ""
    typer.echo("")
    typer.echo(f"{p['title']}")
    typer.echo(f"  r/{p['subreddit']} | posted {fmt_ts(p['created_utc'])} | {p['score']:,} upvotes")
    typer.echo(f"  comments: {s['comments_in_archive']:,} in the archive, "
               f"{s['comments_stored']:,} downloaded{coverage}, {s['comments_kept']:,} after "
               f"cleaning ({s['placeholders']:,} [deleted parent] placeholders)")
    typer.echo(f"  tree depth: {s['max_depth']} | top-level comments: {s['top_level']:,} | "
               f"OP replies: {s['op_replies']:,}")
    if info["media"]:
        ok = sum(1 for m in info["media"] if m["status"] == "ok")
        typer.echo(f"  images: {ok} of {len(info['media'])} downloaded")
        for m in info["media"]:
            if m["status"] == "ok":
                detail = f"{m['width']}x{m['height']}, {m['local_path']}"
            else:
                detail = m["status_text"]
            typer.echo(f"    {m['position']}. {m['kind'].replace('_', ' ')}: {detail}"
                       + (f" - {m['caption']}" if m["caption"] else ""))
    if s["coverage_pct"] is not None and s["coverage_pct"] > 100:
        typer.echo("  Note: more comments than the archive's count; the archive saved the post "
                   "(and its count) before the later comments arrived.")
    if s["capped"]:
        typer.echo(f"  Note: stopped at the cap of {s['max_comments']:,} comments.")
    if s["young"]:
        typer.echo("  Note: the post is less than 3 days old; the archive may be incomplete.")
    typer.echo("  Upvote counts are snapshots from when the archive saved them.")
    typer.echo(f"  thread.md: {path}")


ai_app = typer.Typer(no_args_is_help=True, help="The AI provider used by thread mode.")
app.add_typer(ai_app, name="ai")


@ai_app.command("test")
def ai_test(slot: str = typer.Option("scan", "--slot",
                                     help="Which model to test: scan, label, synthesize or "
                                          "vision.")) -> None:
    """Send one tiny request to the AI provider chosen in Settings and show the reply."""
    from .config import home_dir
    from .llm.keys import KeyStoreError
    from .llm.provider import LLMError
    from .llm.service import test_connection

    try:
        result = test_connection(home_dir(), slot)
    except LLMError as exc:
        details = f"\nDetails: {exc.details}" if exc.details else ""
        raise _fail(f"{exc.message}{details}") from None
    except KeyStoreError as exc:
        raise _fail(str(exc)) from None
    usage = result["usage"]
    cost = "unknown (no prices set)" if usage["usd"] is None else f"${usage['usd']:.6f}"
    typer.echo(f"Provider: {result['provider']} ({result['base_url']})")
    typer.echo(f"Model ({result['slot']}): {result['model']}")
    typer.echo(f"Reply: {result['reply']!r}")
    if result["note"]:
        typer.echo(f"Note: {result['note']}")
    typer.echo(f"Took {result['seconds']} s; {usage['input_tokens']} input and "
               f"{usage['output_tokens']} output tokens"
               + (" (estimated)" if usage["estimated"] else "") + f"; cost {cost}.")


@app.command()
def ui(
    port: Optional[int] = typer.Option(None, "--port", help="Local port (default 8765)."),
    no_browser: bool = typer.Option(False, "--no-browser", help="Do not open the browser."),
) -> None:
    """Open the local web interface (served on 127.0.0.1 only)."""
    from .server import serve
    serve(port, open_browser=not no_browser)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")   # Windows consoles
    app()


if __name__ == "__main__":
    main()
