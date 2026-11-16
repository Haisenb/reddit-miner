"""fetch: date windows, pagination, idempotency, resume, top-posts strategy, estimate gate."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from reddit_miner import config, db, fetch
from reddit_miner.api import ApiError, ArcticShiftClient
from reddit_miner.cli import app

from conftest import PAGE_SIZE, SINCE, SINCE_ARG, SUB, UNTIL, UNTIL_ARG, make_post

runner = CliRunner()
FETCH = ["fetch", "r/Bookkeeping", "--since", SINCE_ARG, "--until", UNTIL_ARG]


def ids(conn, table, where="1=1"):
    return {r[0] for r in conn.execute(f"SELECT id FROM {table} WHERE {where}")}


# ---- --days / --since conversion -------------------------------------------------------------

def test_days_to_window_is_n_full_days_up_to_now():
    now = 1_794_787_200 + 3_723          # 2026-11-16 01:02:03 UTC
    since, until = fetch.days_to_window(15, now)
    assert until == now
    assert until - since == 15 * 86400
    assert fetch.fmt_ts(since) == "2026-11-01 01:02 UTC"
    with pytest.raises(ValueError):
        fetch.days_to_window(0, now)


def test_dates_to_window_until_is_inclusive_and_capped_at_now():
    now = 1_794_787_200
    assert fetch.dates_to_window("2026-10-10", "2026-10-12", now) == (SINCE, UNTIL)
    assert fetch.dates_to_window("2026-10-10", None, now) == (SINCE, now)
    assert fetch.dates_to_window("2026-11-10", "2026-12-31", now)[1] == now
    with pytest.raises(ValueError):
        fetch.dates_to_window("10-10-2026", None, now)
    with pytest.raises(ValueError):
        fetch.dates_to_window("2026-10-12", "2026-10-10", now)


def test_days_window_is_stored_in_fetch_state(conn, cfg, server):
    now = UNTIL + 100
    client = ArcticShiftClient(cfg)
    fetch.run_fetch(conn, cfg, client, SUB, days=3, since=None, until=None, min_post_score=None,
                    max_posts=5, comments_mode="top-posts", yes=True, echo=lambda s: None, now=now)
    state = conn.execute("SELECT * FROM fetch_state WHERE subreddit=?", (SUB,)).fetchone()
    assert (state["since_utc"], state["until_utc"]) == (now - 3 * 86400, now)
    assert state["phase"] == "done"


# ---- pagination and idempotency --------------------------------------------------------------

def test_fetch_paginates_and_stores_everything(home, server):
    result = runner.invoke(app, FETCH)
    assert result.exit_code == 0, result.output
    conn = db.connect(home / "reddit_miner.db")
    assert ids(conn, "posts") == {p["id"] for p in server.posts}
    assert ids(conn, "comments") == {c["id"] for c in server.comments}
    post_pages = [p for p in server.paths() if p == "/api/posts/search"]
    assert len(post_pages) >= len(server.posts) // PAGE_SIZE     # really went page by page
    assert "Estimate: about 30 posts and 154 comments" in result.output
    assert "Coverage report" in result.output
    state = conn.execute("SELECT * FROM fetch_state").fetchone()
    assert state["phase"] == "done" and state["pages_fetched"] > 5


def test_fetch_is_idempotent(home, server):
    assert runner.invoke(app, FETCH).exit_code == 0
    conn = db.connect(home / "reddit_miner.db")
    before = [conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("posts", "comments")]
    assert runner.invoke(app, FETCH).exit_code == 0
    after = [conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("posts", "comments")]
    assert before == after == [30, 138]


def test_items_sharing_a_timestamp_across_a_page_boundary_are_not_lost(home, server):
    ordered = sorted(server.posts, key=lambda p: (p["created_utc"], p["id"]))
    shared = ordered[PAGE_SIZE - 1]["created_utc"]
    for post in ordered[PAGE_SIZE - 2:PAGE_SIZE + 2]:      # two before and two after the boundary
        post["created_utc"] = shared
    assert runner.invoke(app, FETCH).exit_code == 0
    assert len(ids(db.connect(home / "reddit_miner.db"), "posts")) == 30


def test_retries_when_the_api_reports_a_timeout(home, server):
    server.busy_times = 2                                   # config allows 2 retries
    result = runner.invoke(app, FETCH)
    assert result.exit_code == 0, result.output


# ---- resume after interruption ---------------------------------------------------------------

@pytest.mark.parametrize("crash_at", [12, 30])   # mid-thread, and between threads
def test_resume_after_interruption(home, server, tmp_path, monkeypatch, crash_at):
    server.fail_after = crash_at                            # the API dies during the comments
    crashed = runner.invoke(app, FETCH)
    assert crashed.exit_code == 1
    assert "Run the same command again to resume" in crashed.output
    conn = db.connect(home / "reddit_miner.db")
    state = conn.execute("SELECT * FROM fetch_state").fetchone()
    assert state["phase"] == "comments" and state["pages_fetched"] > 0
    partial = len(ids(conn, "comments"))
    done_before = ids(conn, "posts", "comments_fetched_at IS NOT NULL")
    assert 0 < partial < 138 and len(done_before) < 30

    server.fail_after = None
    first_run_requests = len(server.requests)
    resumed = runner.invoke(app, FETCH)
    assert resumed.exit_code == 0, resumed.output
    assert "Resuming the unfinished fetch" in resumed.output
    resumed_requests = server.requests[first_run_requests:]
    assert not [p for p, _ in resumed_requests if p == "/api/posts/search"]   # posts not redone
    comment_calls = [q for p, q in resumed_requests if p == "/api/comments/search"]
    assert not {q["link_id"] for q in comment_calls} & done_before   # finished threads skipped
    if crash_at == 12:      # stopped inside a long thread: continue from its saved cursor
        assert not done_before and state["current_post_id"] == comment_calls[0]["link_id"]
        assert int(comment_calls[0]["after"]) == state["comments_cursor"] - 1 > 0
    else:
        assert len(done_before) >= 4
    assert len(ids(conn, "comments")) == 138 > partial

    # the result is identical to a run that was never interrupted
    clean_home = tmp_path / "clean"
    clean_home.mkdir()
    (clean_home / "config.yaml").write_text((home / "config.yaml").read_text())
    monkeypatch.setenv("REDDIT_MINER_HOME", str(clean_home))
    assert runner.invoke(app, FETCH).exit_code == 0
    clean = db.connect(clean_home / "reddit_miner.db")
    for table in ("posts", "comments"):
        cols = "id, body, author_hash, score" if table == "comments" else "id, title, body, score"
        query = f"SELECT {cols} FROM {table} ORDER BY id"
        assert [tuple(r) for r in conn.execute(query)] == [tuple(r) for r in clean.execute(query)]


def test_resume_mid_posts_continues_from_the_checkpoint(conn, cfg, server):
    kwargs = dict(days=None, since=SINCE_ARG, until=UNTIL_ARG, min_post_score=None, max_posts=2000,
                  comments_mode="top-posts", yes=True, echo=lambda s: None)
    server.fail_after = 4                                   # 2 count calls + 2 pages of posts
    with pytest.raises(ApiError):
        fetch.run_fetch(conn, cfg, ArcticShiftClient(cfg), SUB, **kwargs)
    conn.rollback()
    state = conn.execute("SELECT * FROM fetch_state").fetchone()
    assert state["phase"] == "posts" and state["posts_cursor"] > SINCE
    # two pages; the second re-reads the boundary row of the first (tie safety), so 7 + 6
    assert len(ids(conn, "posts")) == 2 * PAGE_SIZE - 1
    server.fail_after = None
    mark = len(server.requests)
    fetch.run_fetch(conn, cfg, ArcticShiftClient(cfg), SUB, **kwargs)
    first_resumed = next(q for p, q in server.requests[mark:] if p == "/api/posts/search")
    assert int(first_resumed["after"]) == state["posts_cursor"] - 1    # not from the beginning
    assert len(ids(conn, "posts")) == 30


def test_resume_reuses_the_stored_days_window(conn, cfg, server):
    now = UNTIL + 100
    kwargs = dict(days=3, since=None, until=None, min_post_score=None, max_posts=2000,
                  comments_mode="top-posts", yes=True, echo=lambda s: None)
    server.fail_after = 5
    with pytest.raises(ApiError):
        fetch.run_fetch(conn, cfg, ArcticShiftClient(cfg), SUB, now=now, **kwargs)
    conn.rollback()
    server.fail_after = None
    mark = len(server.requests)
    fetch.run_fetch(conn, cfg, ArcticShiftClient(cfg), SUB, now=now + 7200, **kwargs)  # 2h later
    befores = {q["before"] for p, q in server.requests[mark:] if p == "/api/posts/search"}
    assert befores == {str(now)}                            # the original window, not a new one


# ---- large-subreddit behaviour ---------------------------------------------------------------

def test_top_posts_strategy_only_fetches_comments_for_the_top_posts(home, server):
    result = runner.invoke(app, FETCH + ["--max-posts", "3"])
    assert result.exit_code == 0, result.output
    ranked = sorted(server.posts, key=lambda p: (-(p["score"] + p["num_comments"]),
                                                 p["created_utc"], p["id"]))
    top3 = {p["id"] for p in ranked[:3]}
    requested = {q["link_id"] for p, q in server.requests if p == "/api/comments/search"}
    assert requested == top3
    conn = db.connect(home / "reddit_miner.db")
    assert len(ids(conn, "posts")) == 30                    # every post is still stored
    assert ids(conn, "posts", "comments_fetched_at IS NOT NULL") == top3
    assert {r[0] for r in conn.execute("SELECT DISTINCT link_id FROM comments")} == \
        {"t3_" + i for i in top3}
    assert "top 3 of 30 posts" in result.output


def test_min_post_score_limits_which_posts_get_comments(home, server):
    assert runner.invoke(app, FETCH + ["--min-post-score", "6"]).exit_code == 0
    expected = {p["id"] for p in server.posts if p["score"] >= 6}
    requested = {q["link_id"] for p, q in server.requests if p == "/api/comments/search"}
    assert requested == expected and len(expected) == 4


def test_comments_all_mode_pages_through_the_whole_window(home, server):
    result = runner.invoke(app, FETCH + ["--comments", "all"])
    assert result.exit_code == 0, result.output
    comment_calls = [q for p, q in server.requests if p == "/api/comments/search"]
    assert comment_calls and all("link_id" not in q and q["subreddit"] == SUB for q in comment_calls)
    conn = db.connect(home / "reddit_miner.db")
    in_window = {c["id"] for c in server.comments if SINCE <= c["created_utc"] < UNTIL}
    assert ids(conn, "comments") == in_window
    assert len(ids(conn, "posts", "comments_fetched_at IS NOT NULL")) == 30


def test_default_comment_mode_is_top_posts(home, server):
    assert runner.invoke(app, FETCH).exit_code == 0
    calls = [q for p, q in server.requests if p == "/api/comments/search"]
    assert all("link_id" in q for q in calls)
    first_page = {}
    for q in calls:
        first_page.setdefault(q["link_id"], q)
    # found by the live test: the API rejects after=0, so a thread's first page sends no `after`
    assert len(first_page) == 30 and all("after" not in q for q in first_page.values())


def test_estimate_over_two_hours_stops_and_asks_for_yes(home, server):
    server.count_override = {"posts": 400_000, "comments": 9_000_000}
    (home / "config.yaml").write_text("salt: test-salt\nrate_limit_per_sec: 1\nmax_retries: 2\n")
    result = runner.invoke(app, FETCH)
    assert result.exit_code == 2
    assert "400,000 posts" in result.output and "9,000,000 comments" in result.output
    assert "--yes" in result.output and "hours" in result.output
    assert set(server.paths()) == {"/api/time_series"}      # nothing was downloaded
    conn = db.connect(home / "reddit_miner.db")
    assert conn.execute("SELECT COUNT(*) FROM fetch_state").fetchone()[0] == 0


def test_estimate_arithmetic(cfg, server):
    server.count_override = {"posts": 5000, "comments": 80_000}
    est = fetch.estimate(ArcticShiftClient(cfg), SUB, SINCE, UNTIL, "top-posts", 2000, 1.0, 0)
    pages = -(-5000 // PAGE_SIZE)
    assert est == {"posts": 5000, "comments": 80_000, "comments_to_fetch": 80_000,
                   "seconds": est["requests"] * fetch.TYPICAL_RESPONSE_SEC,
                   "requests": pages + 2000 + -(-80_000 // PAGE_SIZE)}


def test_fetch_argument_validation(home, server):
    assert runner.invoke(app, ["fetch", "r/Bookkeeping"]).exit_code == 1
    assert runner.invoke(app, ["fetch", "r/Bookkeeping", "--days", "3", "--since", SINCE_ARG]).exit_code == 1
    assert runner.invoke(app, ["fetch", "r/Bookkeeping", "--days", "3", "--comments", "some"]).exit_code == 1
    assert runner.invoke(app, ["fetch", "not a sub!", "--days", "3"]).exit_code == 1
    assert server.requests == []


# ---- coverage report -------------------------------------------------------------------------

def test_coverage_flags_thin_days_and_recent_archive_lag(conn, cfg):
    day0 = 1_790_000_000 - 1_790_000_000 % 86400
    per_day = [10, 11, 9, 1, 10, 12, 10, 2, 0]              # day 3 is a gap; last two look cut off
    posts = [make_post(f"d{d}n{i}", created_utc=day0 + d * 86400 + 60 * i)
             for d, n in enumerate(per_day) for i in range(n)]
    db.upsert_posts(conn, posts, cfg)
    now = day0 + len(per_day) * 86400
    report = fetch.coverage(conn, "testsub", day0, now, now=now)
    assert [d["posts"] for d in report["days"]] == per_day
    assert report["first_post_utc"] == day0 and report["posts"] == sum(per_day)
    low = [d["date"] for d in report["days"] if d["low"]]
    assert len(low) == 3 and report["low_days"] == low
    assert report["recent_low_days"] == low[1:]
    text = "\n".join(fetch.format_coverage(report))
    assert "suspiciously few" in text and "archive can lag by 1 to 3 days" in text
    assert low[0] in text.split("WARNING")[1]


def test_coverage_stays_quiet_when_days_are_even(conn, cfg):
    day0 = 1_790_000_000 - 1_790_000_000 % 86400
    posts = [make_post(f"e{d}n{i}", created_utc=day0 + d * 86400 + i) for d in range(5)
             for i in range(8)]
    db.upsert_posts(conn, posts, cfg)
    report = fetch.coverage(conn, "testsub", day0, day0 + 5 * 86400, now=day0 + 40 * 86400)
    assert report["low_days"] == [] and "WARNING" not in "\n".join(fetch.format_coverage(report))


# ---- --keep-mod-removed ----------------------------------------------------------------------

def test_keep_mod_removed_is_off_by_default_and_opt_in(home, server):
    with_text = [p["id"] for p in server.posts
                 if p["removed_by_category"] in ("moderator", "automod_filtered")
                 and p["selftext"] not in ("[removed]", "[deleted]", "")]
    assert len(with_text) == 1                               # one such post in the recording
    assert runner.invoke(app, FETCH).exit_code == 0
    conn = db.connect(home / "reddit_miner.db")
    query = "SELECT body, body_deleted, removed_by FROM posts WHERE id=?"
    assert conn.execute(query, with_text).fetchone()[:] == (None, 1, "automod_filtered")

    result = runner.invoke(app, FETCH + ["--keep-mod-removed"])
    assert result.exit_code == 0, result.output
    body, deleted, removed_by = conn.execute(query, with_text).fetchone()
    assert body and deleted == 1 and removed_by == "automod_filtered"
    assert '"keep_mod_removed": true' in conn.execute("SELECT args FROM fetch_state").fetchone()[0]
    # posts removed by Reddit, or whose text is already gone, are never kept
    assert conn.execute("SELECT COUNT(*) FROM posts WHERE body_deleted=1 AND body IS NOT NULL"
                        ).fetchone()[0] == 1
