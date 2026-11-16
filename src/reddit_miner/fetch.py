"""Download posts and comments from Arctic Shift with resumable checkpoints."""

from __future__ import annotations

import json
import math
import sqlite3
import statistics
import time
from datetime import datetime, timedelta, timezone
from typing import Callable

from .api import ApiError, ArcticShiftClient
from .config import Config
from .db import now_ts, upsert_comments, upsert_posts

DAY = 86400
ASSUMED_PAGE_SIZE = 100          # limit=auto returns 100-1000; estimate with the worst case
MAX_UNATTENDED_SEC = 2 * 3600    # longer estimates need --yes
LOW_DAY_RATIO = 0.3              # a day under 30% of the median daily volume is suspicious
DEFAULT_MAX_COMMENTS_PER_POST = 1000   # top-posts mode; 0 means no cap
# The archive needs about this long to answer one page (measured on real runs: 245 requests
# in 425 s and 255 in 469 s), so a request costs more than the 1 second rate limit suggests.
TYPICAL_RESPONSE_SEC = 1.7
PACE_AFTER_REQUESTS = 5          # from here on, the measured time per request is used


def request_seconds(rate: float) -> float:
    """Expected seconds per request before anything has been measured."""
    return max(1.0 / rate, TYPICAL_RESPONSE_SEC) if rate > 0 else 0.0


class FetchStopped(Exception):
    """The run was not started (needs --yes or a tighter filter)."""


class FetchInterrupted(Exception):
    """should_stop() asked the run to stop; the checkpoint is saved and it can be resumed."""


def days_to_window(days: int, now: int) -> tuple[int, int]:
    """--days N: the last N full 24-hour days ending now (UTC)."""
    if days < 1:
        raise ValueError("--days must be at least 1")
    return now - days * DAY, now


def dates_to_window(since: str, until: str | None, now: int) -> tuple[int, int]:
    """--since/--until as YYYY-MM-DD (UTC). --until is inclusive of that whole day."""
    def parse(text: str) -> datetime:
        try:
            return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            raise ValueError(f"'{text}' is not a date in YYYY-MM-DD format") from None
    start = int(parse(since).timestamp())
    end = min(int((parse(until) + timedelta(days=1)).timestamp()), now) if until else now
    if start >= end:
        raise ValueError("--since must be earlier than --until (and not in the future)")
    return start, end


def fmt_ts(ts: int | None) -> str:
    if ts is None:
        return "-"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def fmt_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 90:
        return f"{seconds} sec"
    if seconds < 5400:
        return f"{round(seconds / 60)} min"
    return f"{seconds / 3600:.1f} hours"


def estimate(client: ArcticShiftClient, sub: str, since: int, until: int, mode: str,
             max_posts: int, rate: float,
             max_comments_per_post: int | None = DEFAULT_MAX_COMMENTS_PER_POST) -> dict:
    """Ask the count endpoint how big the window is and turn that into a run-time estimate.

    This is an upper bound made before any post is known. Once the posts are downloaded the
    run replaces it with an estimate from the real comment count of every selected post.
    """
    posts = client.count(sub, "posts", since, until)
    comments = client.count(sub, "comments", since, until)
    post_pages = max(1, math.ceil(posts / ASSUMED_PAGE_SIZE))
    if mode == "top-posts":
        selected = min(max_posts, posts)
        wanted = min(comments, selected * max_comments_per_post) if max_comments_per_post \
            else comments
        # one request per selected post, plus extra pages for long threads (upper bound)
        requests = post_pages + selected + math.ceil(wanted / ASSUMED_PAGE_SIZE)
    else:
        wanted = comments
        requests = post_pages + max(1, math.ceil(comments / ASSUMED_PAGE_SIZE))
    return {"posts": posts, "comments": comments, "comments_to_fetch": wanted,
            "requests": requests, "seconds": requests * request_seconds(rate)}


def _paginate(client: ArcticShiftClient, kind: str, params: dict, cursor: int | None,
              on_page: Callable[[list[dict], int], bool | None]) -> None:
    """Walk created_utc ascending from `cursor` (inclusive), calling on_page(rows, new_cursor).
    Paging stops early when on_page returns True.

    The API's `after` is exclusive, so each request asks for after=cursor-1 and the rows already
    seen at the boundary second are filtered out. Nothing sharing a timestamp is skipped.
    With cursor=None the first request has no `after` at all (the API rejects after=0).
    """
    boundary: set[str] = set()
    while True:
        rows = client.search(kind, after=cursor - 1 if cursor is not None else None, **params)
        fresh = [r for r in rows if r.get("id") not in boundary]
        if not fresh:
            return
        max_ts = max(int(r["created_utc"]) for r in rows)
        if max_ts == cursor and len(rows) >= ASSUMED_PAGE_SIZE:
            cursor, boundary = max_ts + 1, set()   # a whole page inside one second: step past it
        else:
            boundary = {r["id"] for r in rows if int(r["created_utc"]) == max_ts}
            cursor = max_ts
        if on_page(fresh, cursor) or len(rows) < ASSUMED_PAGE_SIZE:
            return   # limit=auto always fills at least 100 rows when more exist


def _state(conn: sqlite3.Connection, sub: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM fetch_state WHERE subreddit=?", (sub,)).fetchone()


def select_top_posts(conn: sqlite3.Connection, sub: str, since: int, until: int,
                     max_posts: int, min_post_score: int | None) -> list[str]:
    """The posts whose comments get downloaded: top N by upvotes + comment count."""
    rows = conn.execute(
        "SELECT id FROM posts WHERE subreddit=? AND created_utc>=? AND created_utc<? "
        "AND score>=? ORDER BY (score + num_comments) DESC, created_utc ASC, id ASC LIMIT ?",
        (sub, since, until, min_post_score if min_post_score is not None else -10**9, max_posts),
    ).fetchall()
    return [r["id"] for r in rows]


def run_fetch(conn: sqlite3.Connection, cfg: Config, client: ArcticShiftClient, sub: str, *,
              days: int | None, since: str | None, until: str | None,
              min_post_score: int | None, max_posts: int, comments_mode: str, yes: bool,
              echo: Callable[[str], None], now: int | None = None,
              keep_mod_removed: bool = False,
              progress: Callable[[dict], None] | None = None,
              should_stop: Callable[[], bool] | None = None,
              max_comments_per_post: int | None = DEFAULT_MAX_COMMENTS_PER_POST) -> dict:
    """Run (or resume) a fetch. `progress` receives a dict after every page; `should_stop` is
    asked after every page and, when true, ends the run with FetchInterrupted.

    In top-posts mode at most `max_comments_per_post` comments are downloaded per post (the
    earliest ones, because the archive only pages by time); 0 or None means no cap.
    """
    now = now if now is not None else now_ts()
    cap = int(max_comments_per_post or 0) if comments_mode == "top-posts" else 0
    arg_values = {"days": days, "since": since, "until": until, "mode": comments_mode,
                  "min_post_score": min_post_score, "max_posts": max_posts,
                  "max_comments_per_post": cap}
    if keep_mod_removed:
        arg_values["keep_mod_removed"] = True
    args = json.dumps(arg_values, sort_keys=True)
    est: dict | None = None

    state = _state(conn, sub)
    resuming = bool(state and state["phase"] != "done" and state["args"] == args)
    if resuming:
        since_ts, until_ts = state["since_utc"], state["until_utc"]
        echo(f"Resuming the unfinished fetch of r/{sub} "
             f"({fmt_ts(since_ts)} to {fmt_ts(until_ts)}, phase: {state['phase']}).")
    elif days is not None:
        since_ts, until_ts = days_to_window(days, now)
    else:
        since_ts, until_ts = dates_to_window(since, until, now)

    echo(f"Window: {fmt_ts(since_ts)} to {fmt_ts(until_ts)}")
    try:
        est = estimate(client, sub, since_ts, until_ts, comments_mode, max_posts,
                       cfg.rate_limit_per_sec, cap)
    except ApiError as exc:
        if not yes:
            raise FetchStopped(f"Could not get an estimate from the count endpoint ({exc}). "
                               "Re-run with --yes to download anyway.") from exc
        echo(f"Warning: no estimate available ({exc}); continuing because of --yes.")
    else:
        echo(f"Estimate: about {est['posts']:,} posts and {est['comments']:,} comments in the "
             f"window; up to {est['requests']:,} requests, at most roughly "
             f"{fmt_duration(est['seconds'])} at {cfg.rate_limit_per_sec:g} request/sec.")
        if est["posts"] == 0:
            echo("Warning: the archive reports no posts here. Check the subreddit name and dates.")
        if est["seconds"] > MAX_UNATTENDED_SEC and not yes:
            raise FetchStopped(
                "That is over 2 hours. Re-run with --yes to go ahead, or tighten the filter "
                "(fewer --days, a lower --max-posts, or --comments top-posts).")

    if not resuming:
        conn.execute(
            "INSERT OR REPLACE INTO fetch_state (subreddit, since_utc, until_utc, args, "
            "comments_mode, min_post_score, max_posts, phase, posts_cursor, comments_cursor, "
            "current_post_id, pages_fetched, started_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?, 'posts', ?, NULL, NULL, 0, ?, ?)",
            (sub, since_ts, until_ts, args, comments_mode, min_post_score, max_posts,
             since_ts, now_ts(), now_ts()))
        conn.commit()
        state = _state(conn, sub)
    started_at = state["started_at"]

    def checkpoint(**fields) -> None:
        fields["updated_at"] = now_ts()
        sets = ", ".join(f"{k}=?" for k in fields)
        conn.execute(f"UPDATE fetch_state SET {sets} WHERE subreddit=?", (*fields.values(), sub))

    counters = {"phase": "posts", "threads_done": 0, "threads_total": 0}
    clock = {"start": time.monotonic(), "requests": client.requests_made, "page_rows":
             ASSUMED_PAGE_SIZE}
    plan: dict = {"weights": {}, "done": set()}   # top-posts: expected requests per post

    def pace() -> float:
        """Seconds per request: measured on this run once there is enough to measure."""
        made = client.requests_made - clock["requests"]
        if made >= PACE_AFTER_REQUESTS:
            return (time.monotonic() - clock["start"]) / made
        return request_seconds(cfg.rate_limit_per_sec)

    def post_weight(num_comments: int) -> int:
        wanted = min(num_comments, cap) if cap else num_comments
        return max(1, math.ceil(wanted / clock["page_rows"]))

    def outlook(pages: int) -> tuple[float, float | None]:
        """(fraction done, seconds left) from what is known right now."""
        est_requests = est["requests"] if est else None
        if counters["phase"] == "done":
            return 1.0, 0.0
        if comments_mode == "top-posts" and counters["phase"] == "comments" and plan["weights"]:
            total = sum(plan["weights"].values())
            left = sum(w for pid, w in plan["weights"].items() if pid not in plan["done"])
            return 0.15 + 0.85 * (1 - left / total), left * pace()
        if est_requests is None:
            return 0.0, None
        left = max(1, est_requests - pages)
        if comments_mode == "top-posts":      # still downloading posts
            post_pages = max(1, math.ceil(est["posts"] / ASSUMED_PAGE_SIZE))
            return 0.15 * min(1.0, pages / post_pages), left * pace()
        return min(0.99, pages / est_requests), left * pace()

    def page_done() -> None:
        conn.execute("UPDATE fetch_state SET pages_fetched=pages_fetched+1 WHERE subreddit=?",
                     (sub,))
        conn.commit()   # rows and checkpoint land in the same transaction
        tick()

    def tick() -> None:
        """Report progress and honour a stop request. Only called right after a commit."""
        if progress:
            pages = conn.execute("SELECT pages_fetched FROM fetch_state WHERE subreddit=?",
                                 (sub,)).fetchone()[0]
            fraction, seconds_left = outlook(pages)
            progress({**counters, "pages_fetched": pages, "comments_mode": comments_mode,
                      "fraction": fraction,
                      "eta_sec": None if seconds_left is None else round(seconds_left),
                      "since_utc": since_ts, "until_utc": until_ts})
        if should_stop and should_stop():
            raise FetchInterrupted()

    # ---- phase 1: posts -------------------------------------------------------------------
    if state["phase"] == "posts":
        stored = 0

        def on_posts(rows: list[dict], cursor: int) -> None:
            nonlocal stored
            stored += upsert_posts(conn, rows, cfg, keep_mod_removed=keep_mod_removed)
            checkpoint(posts_cursor=cursor)
            page_done()
            echo(f"  posts: {stored:,} stored (up to {fmt_ts(cursor)})")

        _paginate(client, "posts", {"subreddit": sub, "before": until_ts},
                  state["posts_cursor"] or since_ts, on_posts)
        checkpoint(phase="comments", comments_cursor=None, current_post_id=None)
        conn.commit()

    # ---- phase 2: comments ----------------------------------------------------------------
    state = _state(conn, sub)
    counters["phase"] = "comments"
    if state["phase"] == "comments":
        if comments_mode == "all":
            stored = 0

            def on_comments(rows: list[dict], cursor: int) -> None:
                nonlocal stored
                stored += upsert_comments(conn, rows, cfg)
                checkpoint(comments_cursor=cursor)
                page_done()
                echo(f"  comments: {stored:,} stored (up to {fmt_ts(cursor)})")

            _paginate(client, "comments", {"subreddit": sub, "before": until_ts},
                      state["comments_cursor"] or since_ts, on_comments)
            conn.execute(
                "UPDATE posts SET comments_fetched_at=? WHERE subreddit=? AND created_utc>=? "
                "AND created_utc<? AND score>=?",
                (now_ts(), sub, since_ts, until_ts,
                 min_post_score if min_post_score is not None else -10**9))
        else:
            selected = select_top_posts(conn, sub, since_ts, until_ts, max_posts, min_post_score)
            total_posts = conn.execute(
                "SELECT COUNT(*) FROM posts WHERE subreddit=? AND created_utc>=? AND created_utc<?",
                (sub, since_ts, until_ts)).fetchone()[0]
            echo(f"Fetching comments for the top {len(selected):,} of {total_posts:,} posts "
                 "(by upvotes + comment count).")
            done_ids = {r["id"] for r in conn.execute(
                "SELECT id FROM posts WHERE subreddit=? AND comments_fetched_at>=?",
                (sub, started_at))}
            counters["threads_total"] = len(selected)
            # the real comment count of every selected post replaces the first rough estimate
            counts = {r["id"]: r["num_comments"] for r in conn.execute(
                "SELECT id, num_comments FROM posts WHERE subreddit=? AND created_utc>=? "
                "AND created_utc<?", (sub, since_ts, until_ts))}
            plan["weights"] = {pid: post_weight(counts.get(pid, 0)) for pid in selected}
            plan["done"] = set(done_ids)
            expected = sum(min(counts.get(p, 0), cap) if cap else counts.get(p, 0)
                           for p in selected)
            to_do = sum(w for p, w in plan["weights"].items() if p not in plan["done"])
            echo(f"These posts hold about {sum(counts.get(p, 0) for p in selected):,} comments; "
                 f"{expected:,} will be downloaded"
                 + (f" (at most {cap:,} per post)" if cap else "")
                 + f". About {to_do:,} requests, roughly {fmt_duration(to_do * pace())}.")
            for index, pid in enumerate(selected, 1):
                counters["threads_done"] = index - 1
                if pid in done_ids:
                    continue
                state = _state(conn, sub)
                cursor = state["comments_cursor"] if state["current_post_id"] == pid else None
                have = conn.execute("SELECT COUNT(*) FROM comments WHERE link_id=?",
                                    ("t3_" + pid,)).fetchone()[0] if cursor is not None else 0
                fetched = {"n": have}

                def on_thread(rows: list[dict], new_cursor: int, pid: str = pid,
                              fetched: dict = fetched) -> bool:
                    upsert_comments(conn, rows, cfg)
                    fetched["n"] += len(rows)
                    if len(rows) > clock["page_rows"]:      # the server gives bigger pages
                        clock["page_rows"] = len(rows)
                        for other in plan["weights"]:
                            if other not in plan["done"]:
                                plan["weights"][other] = post_weight(counts.get(other, 0))
                    checkpoint(current_post_id=pid, comments_cursor=new_cursor)
                    page_done()
                    return bool(cap) and fetched["n"] >= cap

                _paginate(client, "comments", {"link_id": pid}, cursor, on_thread)
                conn.execute("UPDATE posts SET comments_fetched_at=? WHERE id=?", (now_ts(), pid))
                checkpoint(current_post_id=None, comments_cursor=None)
                conn.commit()
                plan["done"].add(pid)
                counters["threads_done"] = index
                if index % 25 == 0 or index == len(selected):
                    echo(f"  comments: {index:,}/{len(selected):,} posts done")
                tick()
        checkpoint(phase="done")
        conn.commit()
    counters["phase"] = "done"

    report = coverage(conn, sub, since_ts, until_ts, now)
    for line in format_coverage(report):
        echo(line)
    return report


def coverage(conn: sqlite3.Connection, sub: str, since: int, until: int,
             now: int | None = None) -> dict:
    """Posts per UTC day in the window, with days that look incomplete."""
    now = now if now is not None else now_ts()
    row = conn.execute(
        "SELECT MIN(created_utc) AS first, MAX(created_utc) AS last, COUNT(*) AS n FROM posts "
        "WHERE subreddit=? AND created_utc>=? AND created_utc<?", (sub, since, until)).fetchone()
    counts = {r["day"]: r["n"] for r in conn.execute(
        "SELECT created_utc / 86400 AS day, COUNT(*) AS n FROM posts WHERE subreddit=? "
        "AND created_utc>=? AND created_utc<? GROUP BY day", (sub, since, until))}
    days = []
    for day in range(since // DAY, (until - 1) // DAY + 1):
        start, end = day * DAY, (day + 1) * DAY
        fraction = (min(end, until) - max(start, since)) / DAY
        days.append({"date": datetime.fromtimestamp(start, tz=timezone.utc).strftime("%Y-%m-%d"),
                     "posts": counts.get(day, 0), "fraction": round(fraction, 3), "end": end})
    full = [d["posts"] for d in days if d["fraction"] == 1] or [d["posts"] for d in days]
    median = statistics.median(full) if full else 0
    low = []
    for d in days:
        expected = median * d["fraction"]
        d["low"] = bool(expected >= 1 and d["posts"] < LOW_DAY_RATIO * expected)
        if d["low"]:
            low.append(d["date"])
    recent_low = [d["date"] for d in days if d["low"] and d["end"] > now - 3 * DAY]
    for d in days:
        del d["end"]
    return {"since": since, "until": until, "posts": row["n"], "first_post_utc": row["first"],
            "last_post_utc": row["last"], "median_posts_per_day": median, "days": days,
            "low_days": low, "recent_low_days": recent_low,
            "scores_not_final": until > now - 2 * DAY}


def format_coverage(report: dict) -> list[str]:
    lines = ["", "Coverage report",
             f"  posts stored in window: {report['posts']:,}",
             f"  first post: {fmt_ts(report['first_post_utc'])}",
             f"  last post:  {fmt_ts(report['last_post_utc'])}",
             f"  posts per day (median {report['median_posts_per_day']:g}):"]
    peak = max((d["posts"] for d in report["days"]), default=0) or 1
    for d in report["days"]:
        bar = "#" * round(30 * d["posts"] / peak)
        note = "  <-- suspiciously few" if d["low"] else ""
        partial = " (partial day)" if d["fraction"] < 1 else ""
        lines.append(f"    {d['date']}  {d['posts']:>6,}  {bar}{note}{partial}")
    older_low = [d for d in report["low_days"] if d not in report["recent_low_days"]]
    if older_low:
        lines.append(f"  WARNING: {len(older_low)} day(s) have suspiciously few posts: "
                     f"{', '.join(older_low)}. The archive may have gaps there.")
    if report["recent_low_days"]:
        lines.append(f"  WARNING: the most recent day(s) look incomplete "
                     f"({', '.join(report['recent_low_days'])}). The archive can lag by 1 to 3 "
                     "days; run the same fetch again later to fill them in.")
    if report["scores_not_final"]:
        lines.append("  Note: upvote and comment counts for posts from the last ~36 hours are "
                     "not final yet in the archive.")
    return lines
