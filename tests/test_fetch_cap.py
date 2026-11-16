"""fetch: the max-comments-per-post cap and the estimate built from real comment counts."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from reddit_miner import db, fetch
from reddit_miner.api import ApiError, ArcticShiftClient
from reddit_miner.cli import app

from conftest import PAGE_SIZE, SINCE, SINCE_ARG, SUB, UNTIL, UNTIL_ARG

runner = CliRunner()
FETCH = ["fetch", "r/Bookkeeping", "--since", SINCE_ARG, "--until", UNTIL_ARG]


def per_post(conn):
    return {r[0]: r[1] for r in conn.execute("SELECT link_id, COUNT(*) FROM comments GROUP BY 1")}


def run(conn, cfg, **over):
    kwargs = dict(days=None, since=SINCE_ARG, until=UNTIL_ARG, min_post_score=None, max_posts=2000,
                  comments_mode="top-posts", yes=True, echo=lambda s: None)
    kwargs.update(over)
    return fetch.run_fetch(conn, cfg, ArcticShiftClient(cfg), SUB, **kwargs)


def test_cap_limits_comments_per_post(home, server):
    result = runner.invoke(app, FETCH + ["--max-comments-per-post", "10"])
    assert result.exit_code == 0, result.output
    conn = db.connect(home / "reddit_miner.db")
    counts = per_post(conn)
    full = {}
    for c in server.comments:
        full[c["link_id"]] = full.get(c["link_id"], 0) + 1
    big = [link for link, n in full.items() if n > 10]
    assert len(big) == 4
    for link, n in full.items():
        if n > 10:      # stops at the first page that reaches the cap: 2 pages of 7 minus overlap
            assert 10 <= counts[link] <= 10 + PAGE_SIZE and counts[link] < n
        else:
            assert counts[link] == n                              # small threads are complete
    assert conn.execute("SELECT COUNT(*) FROM posts WHERE comments_fetched_at IS NULL").fetchone()[0] == 0
    assert "(at most 10 per post)" in result.output
    args = json.loads(conn.execute("SELECT args FROM fetch_state").fetchone()[0])
    assert args["max_comments_per_post"] == 10
    # the capped comments are the earliest ones of each thread
    link = big[0]
    earliest = sorted((c["created_utc"], c["id"]) for c in server.comments if c["link_id"] == link)
    stored = {r[0] for r in conn.execute("SELECT id FROM comments WHERE link_id=?", (link,))}
    assert stored == {cid for _, cid in earliest[:len(stored)]}


def test_cap_defaults_to_1000_and_zero_means_no_cap(home, server):
    assert fetch.DEFAULT_MAX_COMMENTS_PER_POST == 1000
    assert runner.invoke(app, FETCH).exit_code == 0
    conn = db.connect(home / "reddit_miner.db")
    assert json.loads(conn.execute("SELECT args FROM fetch_state").fetchone()[0])[
        "max_comments_per_post"] == 1000
    assert conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0] == 138
    assert runner.invoke(app, FETCH + ["--max-comments-per-post", "0"]).exit_code == 0
    assert conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0] == 138
    assert "--max-comments-per-post" in runner.invoke(app, ["fetch", "--help"]).output


def test_cap_is_ignored_in_all_comments_mode(home, server):
    result = runner.invoke(app, FETCH + ["--comments", "all", "--max-comments-per-post", "5"])
    assert result.exit_code == 0, result.output
    conn = db.connect(home / "reddit_miner.db")
    in_window = sum(1 for c in server.comments if SINCE <= c["created_utc"] < UNTIL)
    assert conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0] == in_window


def test_cap_still_holds_after_a_resume_in_the_middle_of_a_thread(conn, cfg, server):
    server.fail_after = 10                       # 2 counts + 5 post pages + 3 pages of thread 1
    with pytest.raises(ApiError):
        run(conn, cfg, max_comments_per_post=30)
    conn.rollback()
    state = conn.execute("SELECT * FROM fetch_state").fetchone()
    assert state["current_post_id"] and 0 < max(per_post(conn).values()) < 30
    server.fail_after = None
    run(conn, cfg, max_comments_per_post=30)
    assert 30 <= per_post(conn)["t3_" + state["current_post_id"]] <= 30 + PAGE_SIZE


def test_first_estimate_takes_the_cap_into_account(cfg, server):
    server.count_override = {"posts": 5000, "comments": 80_000}
    pages = -(-5000 // PAGE_SIZE)
    client = ArcticShiftClient(cfg)
    capped = fetch.estimate(client, SUB, SINCE, UNTIL, "top-posts", 10, 1.0, 100)
    assert capped["comments_to_fetch"] == 1000                  # 10 posts x 100 comments
    assert capped["requests"] == pages + 10 + -(-1000 // PAGE_SIZE)
    uncapped = fetch.estimate(client, SUB, SINCE, UNTIL, "top-posts", 10, 1.0, 0)
    assert uncapped["comments_to_fetch"] == 80_000 and uncapped["requests"] > capped["requests"]
    # time: a request costs more than the 1 second rate limit, as measured on real runs
    assert capped["seconds"] == pytest.approx(capped["requests"] * 1.7)
    assert fetch.request_seconds(0.2) == 5.0 and fetch.request_seconds(1.0) == 1.7


def test_time_left_uses_real_comment_counts_and_the_measured_pace(conn, cfg, server, monkeypatch):
    ticks = {"t": 0.0}

    def slow_clock():                            # every look at the clock is 0.5 s later
        ticks["t"] += 0.5
        return ticks["t"]

    monkeypatch.setattr(fetch.time, "monotonic", slow_clock)
    reports, lines = [], []
    run(conn, cfg, progress=reports.append, echo=lines.append, max_comments_per_post=0)

    counts = {p["id"]: p["num_comments"] for p in server.posts}
    weights = {pid: max(1, -(-n // PAGE_SIZE)) for pid, n in counts.items()}
    refined = next(line for line in lines if "will be downloaded" in line)
    assert f"hold about {sum(counts.values()):,} comments" in refined
    assert f"About {sum(weights.values())} requests" in refined

    comment_reports = [r for r in reports if r["phase"] == "comments"]
    first = comment_reports[0]
    # far more than "one request per thread": long threads need several pages
    assert sum(weights.values()) > len(counts) and first["eta_sec"] > 0
    after_first_thread = next(r for r in comment_reports if r["threads_done"] == 1)
    left = sum(weights.values()) - max(weights.values())        # the biggest thread goes first
    pace = after_first_thread["eta_sec"] / left
    assert 0.3 < pace < 5                                        # seconds per request, measured
    etas = [r["eta_sec"] for r in comment_reports]
    assert etas[-1] == 0 and etas[0] > etas[len(etas) // 2] > etas[-1]   # it counts down
    fractions = [r["fraction"] for r in reports]
    assert fractions == sorted(fractions) and fractions[-1] == 1.0
    assert all(r["eta_sec"] is not None for r in reports)


def test_estimate_updates_when_the_server_returns_bigger_pages(conn, cfg, server, monkeypatch):
    """limit=auto can return up to 1000 rows; the plan adapts to the page size actually seen."""
    import conftest
    monkeypatch.setattr(conftest, "PAGE_SIZE", 40)               # the fake now serves 40 per page
    reports = []
    run(conn, cfg, progress=reports.append, max_comments_per_post=0)
    assert conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0] == 138
    assert reports[-1]["fraction"] == 1.0 and reports[-1]["eta_sec"] == 0
