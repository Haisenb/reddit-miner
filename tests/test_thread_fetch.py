"""Thread mode, phase 1: download one post into the existing tables, resume, summary,
thread.md, CLI, API, and no effect on subreddit mode. No network."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from reddit_miner import build, db, fetch_thread, query, server
from reddit_miner.api import ApiError, ArcticShiftClient
from reddit_miner.cli import app
from reddit_miner.fetch import FetchInterrupted

from conftest import make_comment, make_post

PID = "tp1abc"
URL = f"https://www.reddit.com/r/TestSub/comments/{PID}/a_title/"
runner = CliRunner()


def thread_rows():
    post = make_post(PID, num_comments=20, score=132, selftext="Has anyone tried u/Someone's stack?",
                     _meta={"retrieved_2nd_on": 1_700_090_000})
    t = iter(range(1_700_000_100, 1_700_009_999, 10))

    def c(cid, parent=None, **over):
        return make_comment(cid, PID, parent, created_utc=next(t), **over)

    comments = [
        c("c01", score=40, body="Top comment"),
        c("c02", "c01", score=5, body="A reply"),
        c("c03", "c02", score=-2, body="A deeper reply"),
        c("c04", "c01", score=9, author="op_user", body="OP answers here"),
        c("c05", score=3, body="[deleted]"),
        c("c06", "c05", score=2, body="Reply to a deleted comment"),
        c("c07", score=1, body="[removed]"),
        c("c08", score=1, author="AutoModerator", body="Bot text"),
        c("c09", "c08", score=1, body="Reply to the bot"),
        c("c10", score=4, body="thanks u/SomeName and /u/Other_one"),
        c("c11", score=1, author="user_c10", body="thanks u/SomeName and /u/Other_one"),
    ] + [c(f"c{n}", score=n, body=f"filler {n}") for n in range(12, 21)]
    return post, comments


@pytest.fixture
def fake(server):
    post, comments = thread_rows()
    server.posts, server.comments = [post], comments
    return server


def fetch(conn, cfg, **kw):
    client = ArcticShiftClient(cfg)
    try:
        return fetch_thread.run(conn, cfg, client, PID, **kw)
    finally:
        client.close()


def test_fetch_stores_post_and_comments_in_the_existing_tables(conn, cfg, fake):
    info = fetch(conn, cfg, source_url=URL)
    post = conn.execute("SELECT * FROM posts WHERE id=?", (PID,)).fetchone()
    assert post["subreddit"] == "testsub" and post["title"] == f"Title {PID}"
    assert post["author_hash"].startswith("u_") and post["comments_fetched_at"] is None
    assert conn.execute("SELECT COUNT(*) FROM comments WHERE link_id=?",
                        ("t3_" + PID,)).fetchone()[0] == 20
    # authors are hashed on the way in; no raw name is stored anywhere
    for table in ("posts", "comments"):
        for row in conn.execute(f"SELECT * FROM {table}"):
            assert "op_user" not in str(tuple(row)) and "user_c" not in str(tuple(row))
    state = conn.execute("SELECT * FROM thread_posts WHERE post_id=?", (PID,)).fetchone()
    assert state["phase"] == "done" and state["comments_fetched"] == 20
    assert state["source_url"] == URL and state["archive_retrieved_utc"] == 1_700_090_000
    s = info["stats"]
    assert s["comments_in_archive"] == 20 and s["comments_stored"] == 20
    assert s["comments_kept"] == 15 and s["placeholders"] == 1 and s["removed_or_deleted"] == 2
    assert s["max_depth"] == 3 and s["op_replies"] == 1 and s["coverage_pct"] == 100.0
    assert s["complete"] and not s["capped"] and s["young"] is False
    assert info["post"]["url"] == f"https://www.reddit.com/r/testsub/comments/{PID}/"
    assert "u/[user]" in info["post"]["body"] and "Someone" not in info["post"]["body"]
    assert [r for r in fake.paths() if r == "/api/posts/ids"] == ["/api/posts/ids"]


def test_tree_follows_the_cleaning_rules(conn, cfg, fake):
    fetch(conn, cfg)
    tree = {c["id"]: c for c in fetch_thread.load_tree(conn, PID)}
    assert set(tree) == {"c01", "c02", "c03", "c04", "c05", "c06", "c10",
                         *(f"c{n}" for n in range(12, 21))}
    assert tree["c05"]["placeholder"] and tree["c05"]["author"] is None
    assert tree["c06"]["depth"] == 1 and tree["c06"]["parent"] == "c05"
    assert tree["c03"]["depth"] == 2 and tree["c03"]["parent"] == "c02"
    assert tree["c04"]["is_op"] and not tree["c01"]["is_op"]
    assert tree["c01"]["reply_count"] == 2 and tree["c02"]["reply_count"] == 1
    assert tree["c10"]["text"] == "thanks u/[user] and u/[user]"


def test_cap_stops_at_the_first_page_that_reaches_it(conn, cfg, fake):
    info = fetch(conn, cfg, max_comments=8)  # pages of 7 (+6 new): stops after page two
    s = info["stats"]
    assert s["comments_stored"] == 13 and s["capped"] and s["max_comments"] == 8


def test_an_outage_resumes_from_the_last_page(conn, cfg, fake):
    fake.fail_after = 3          # ids + two comment pages, then the network is gone
    with pytest.raises(ApiError):
        fetch(conn, cfg)
    state = conn.execute("SELECT * FROM thread_posts WHERE post_id=?", (PID,)).fetchone()
    assert state["phase"] == "comments" and state["comments_fetched"] == 13
    fake.fail_after = None
    start = len(fake.requests)
    info = fetch(conn, cfg)
    assert info["stats"]["comments_stored"] == 20 and info["stats"]["complete"]
    after = [p for p in fake.requests[start:] if p[0] == "/api/comments/search"]
    assert after and all("after" in params for _, params in after)   # did not start over


def test_stop_request_pauses_and_a_new_run_resumes(conn, cfg, fake):
    calls = {"n": 0}

    def stop():
        calls["n"] += 1
        return calls["n"] == 1

    with pytest.raises(FetchInterrupted):
        fetch(conn, cfg, should_stop=stop)
    assert conn.execute("SELECT comments_fetched FROM thread_posts").fetchone()[0] == 7
    assert fetch(conn, cfg)["stats"]["comments_stored"] == 20


def test_a_finished_post_is_downloaded_again_from_the_start(conn, cfg, fake):
    fetch(conn, cfg)
    start = len(fake.requests)
    fetch(conn, cfg)
    first = [p for p in fake.requests[start:] if p[0] == "/api/comments/search"][0]
    assert "after" not in first[1]


def test_a_post_missing_from_the_archive_is_a_plain_error(conn, cfg, fake):
    fake.posts = []
    with pytest.raises(fetch_thread.ThreadFetchError) as info:
        fetch(conn, cfg)
    assert "not in the Arctic Shift archive" in str(info.value)


def test_young_posts_are_flagged(conn, cfg, fake):
    fetch(conn, cfg)
    assert fetch_thread.summary(conn, PID, now=1_700_000_000 + 3600)["stats"]["young"] is True


def test_thread_md_is_readable_and_safe(conn, cfg, fake):
    fetch(conn, cfg)
    path = fetch_thread.write_thread_md(conn, cfg, PID)
    assert path == cfg.exports_dir / "testsub" / "analyses" / PID / "thread.md"
    text = path.read_text(encoding="utf-8")
    assert text.startswith(f"# Title {PID}\n")
    assert "Downloaded: 20 | After cleaning: 15 | Tree depth: 3" in text
    assert "  - [deleted parent]" not in text and "- [deleted parent]" in text
    assert "(OP)" in text and "[c04](https://www.reddit.com/r/testsub/comments/tp1abc/_/c04/)" in text
    for gone in ("[removed]", "Bot text", "Reply to the bot", "op_user", "SomeName", "Someone"):
        assert gone not in text
    assert "    - **u_" in text          # depth-2 comment indented twice


def test_subreddit_mode_ignores_thread_only_posts(conn, cfg, fake):
    fetch(conn, cfg)
    build.build(conn, cfg, "testsub", "en", lambda s: None)
    assert conn.execute("SELECT COUNT(*) FROM threads").fetchone()[0] == 0
    assert query.list_projects(conn) == []
    # once the subreddit has a project of its own it is listed as usual
    db.upsert_posts(conn, [make_post("other1")], cfg, comments_fetched_at=1)
    conn.commit()
    assert [p["subreddit"] for p in query.list_projects(conn)] == ["testsub"]


def test_cli_thread_fetch(home, fake):
    result = runner.invoke(app, ["thread", "fetch", URL])
    assert result.exit_code == 0, result.output
    assert f"Title {PID}" in result.output
    assert "20 in the archive, 20 downloaded (100% of the archive's count), 15 after cleaning" \
        in result.output
    assert "tree depth: 3" in result.output and "thread.md:" in result.output
    bad = runner.invoke(app, ["thread", "fetch", "https://example.com/nothing"])
    assert bad.exit_code == 1 and "does not look like the address of a Reddit post" in bad.output


# ---- web API -------------------------------------------------------------------------------

@pytest.fixture
def client(home, fake):
    with TestClient(server.create_app(home)) as test_client:
        yield test_client


def wait_done(client, job_id, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.05)
    raise AssertionError(job)


def test_api_thread_fetch_job_and_summary(client, home):
    reply = client.post("/api/thread/fetch", json={"url": URL})
    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["post_id"] == PID and body["subreddit"] == "testsub"
    job = wait_done(client, body["job"]["id"])
    assert job["status"] == "done" and job["kind"] == "thread_fetch"
    assert job["progress"]["comments_stored"] == 20
    info = client.get(f"/api/thread/{PID}").json()
    assert info["info"]["stats"]["comments_kept"] == 15
    assert info["fetch_job"]["status"] == "done" and info["thread_md"].endswith("thread.md")
    comments = client.get(f"/api/thread/{PID}/comments").json()["comments"]
    assert len(comments) == 16 and comments[0]["id"] == "c01"
    # thread jobs stay out of the subreddit-mode views
    assert client.get("/api/jobs?subreddit=testsub").json()["jobs"] == []
    assert client.get("/api/projects").json()["projects"] == []


def test_api_thread_errors_are_plain(client, fake):
    bad = client.post("/api/thread/fetch", json={"url": "not a link"})
    assert bad.status_code == 400 and "Reddit post" in bad.json()["message"]
    fake.posts = []
    missing = client.post("/api/thread/fetch", json={"url": URL})
    assert missing.status_code == 404 and "archive" in missing.json()["message"]
    unknown = client.get("/api/thread/zzzzzz")
    assert unknown.status_code == 404 and "not been downloaded" in unknown.json()["message"]
    fake.fail_after = 0
    down = client.post("/api/thread/fetch", json={"url": URL})
    assert down.status_code == 502 and down.json()["details"]
