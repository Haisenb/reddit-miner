"""Web UI backend: routes, background jobs, pause/resume, crash recovery, SSE, errors."""

from __future__ import annotations

import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from reddit_miner import db, jobs, server
from reddit_miner.config import load_config

from conftest import SINCE_ARG, UNTIL_ARG, make_comment, make_post

FETCH = {"kind": "fetch", "subreddit": "r/Bookkeeping", "since": SINCE_ARG, "until": UNTIL_ARG}


@pytest.fixture
def client(home, server_fake):
    with TestClient(server.create_app(home)) as test_client:
        yield test_client


@pytest.fixture
def server_fake(server):
    return server


def wait_for(client, job_id, statuses=("done", "failed", "paused", "cancelled"), timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in statuses:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} still {job['status']} after {timeout}s: {job}")


def wait_until(condition, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")


def run_fetch_job(client, **extra):
    reply = client.post("/api/jobs", json={**FETCH, **extra})
    assert reply.status_code == 200, reply.text
    return wait_for(client, reply.json()["id"])


# ---- start a job and read the results --------------------------------------------------------

def test_empty_state(client):
    assert client.get("/api/projects").json() == {"projects": []}
    assert client.get("/api/health").json()["app"] == "reddit-miner"
    assert client.get("/api/projects/bookkeeping/coverage").json() == {"available": False}
    threads = client.get("/api/projects/bookkeeping/threads").json()
    assert threads["total"] == 0 and threads["items"] == []


def test_estimate(client, server_fake):
    reply = client.post("/api/estimate", json={"subreddit": "r/Bookkeeping", "since": SINCE_ARG,
                                               "until": UNTIL_ARG})
    est = reply.json()
    assert reply.status_code == 200 and est["posts"] == 30 and est["comments"] == 154
    assert est["over_limit"] is False and est["seconds"] >= 0 and est["subreddit"] == "bookkeeping"
    assert set(server_fake.paths()) == {"/api/time_series"}        # nothing downloaded
    server_fake.count_override = {"posts": 400_000, "comments": 9_000_000}
    load = load_config  # keep the 1 request/sec default for the estimate arithmetic
    (load().home / "config.yaml").write_text("salt: test-salt\nrate_limit_per_sec: 1\n")
    big = client.post("/api/estimate", json={"subreddit": "AskReddit", "days": 15}).json()
    assert big["over_limit"] is True and big["seconds"] > 7200


def test_fetch_job_runs_in_the_background_and_builds_threads(client, home):
    reply = client.post("/api/jobs", json=FETCH)
    assert reply.status_code == 200 and reply.json()["status"] == "queued"   # returns at once
    job = wait_for(client, reply.json()["id"])
    assert job["status"] == "done" and job["error_message"] is None
    progress = job["progress"]
    assert progress["percent"] == 100.0 and progress["posts_stored"] == 30
    assert progress["comments_stored"] == 138 and progress["pages_fetched"] > 5
    assert progress["threads_done"] == progress["threads_total"] == 30 and progress["eta_sec"] == 0
    lines = [entry["line"] for entry in job["log"]]
    assert any("Estimate: about 30 posts" in line for line in lines)
    assert any(line.startswith("Built ") for line in lines) and lines[-1] == "Finished"

    (project,) = client.get("/api/projects").json()["projects"]
    assert project["subreddit"] == "bookkeeping" and project["posts"] == 30
    assert project["comments"] == 138 and project["threads"] >= 4
    assert project["removed_posts"] == 25 and project["last_job"]["status"] == "done"
    assert project["fetch"]["phase"] == "done"

    coverage = client.get("/api/projects/bookkeeping/coverage").json()
    assert coverage["available"] and [d["posts"] for d in coverage["days"]] == [4, 8, 18]
    stats = client.get("/api/projects/bookkeeping/stats").json()
    assert stats["removed_or_deleted_pct"]["posts"] == 83.3          # the "removed share"
    assert stats["removed_posts"]["count"] == 25
    assert stats["removed_posts"]["by"] == {"automod_filtered": 11, "reddit": 10, "moderator": 4}
    assert client.get("/api/jobs?subreddit=bookkeeping").json()["jobs"][0]["id"] == job["id"]


def test_only_one_active_job_per_subreddit(client, server_fake):
    server_fake.gate, server_fake.gate_after = threading.Event(), 3
    first = client.post("/api/jobs", json=FETCH).json()
    second = client.post("/api/jobs", json=FETCH)
    assert second.status_code == 409 and "already has a job" in second.json()["message"]
    server_fake.gate.set()
    assert wait_for(client, first["id"])["status"] == "done"


# ---- pause, resume, cancel -------------------------------------------------------------------

def test_pause_and_resume(client, server_fake, home):
    server_fake.gate, server_fake.gate_after = threading.Event(), 12   # hold it mid-comments
    job_id = client.post("/api/jobs", json=FETCH).json()["id"]
    wait_until(lambda: len(server_fake.requests) >= 12)
    paused = client.post(f"/api/jobs/{job_id}/pause").json()
    assert paused["status"] == "running" and paused["control"] == "pause"   # stops after the page
    server_fake.gate.set()
    job = wait_for(client, job_id)
    assert job["status"] == "paused" and 0 < job["progress"]["percent"] < 100
    assert any("Paused" in entry["line"] for entry in job["log"])
    conn = db.connect(home / "reddit_miner.db")
    partial = conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0]
    assert 0 < partial < 138
    time.sleep(0.3)                                             # it really stays stopped
    assert conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0] == partial

    mark = len(server_fake.requests)
    resumed = client.post(f"/api/jobs/{job_id}/resume").json()
    assert resumed["status"] in ("queued", "running")
    job = wait_for(client, job_id)
    assert job["status"] == "done" and job["progress"]["percent"] == 100.0
    assert conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0] == 138
    assert "/api/posts/search" not in server_fake.paths(mark)      # continued, not restarted
    assert any("Resuming the unfinished fetch" in entry["line"] for entry in job["log"])


def test_cancel_keeps_downloaded_data(client, server_fake, home):
    server_fake.gate, server_fake.gate_after = threading.Event(), 9
    job_id = client.post("/api/jobs", json=FETCH).json()["id"]
    wait_until(lambda: len(server_fake.requests) >= 9)
    client.post(f"/api/jobs/{job_id}/cancel")
    server_fake.gate.set()
    job = wait_for(client, job_id)
    assert job["status"] == "cancelled" and job["finished_at"]
    conn = db.connect(home / "reddit_miner.db")
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 30
    assert client.post(f"/api/jobs/{job_id}/resume").json()["status"] == "cancelled"   # final
    assert client.post("/api/jobs/999/pause").status_code == 404


def test_unfinished_jobs_show_as_paused_after_a_restart_and_resume_with_one_click(home, server):
    server.fail_after = 14
    with TestClient(server_module_app(home)) as first:
        job_id = first.post("/api/jobs", json=FETCH).json()["id"]
        assert wait_for(first, job_id)["status"] == "failed"
    conn = db.connect(home / "reddit_miner.db")
    # simulate a crash: the process died while this job was marked as running
    conn.execute("UPDATE jobs SET status='running', error_message=NULL WHERE id=?", (job_id,))
    queued = jobs.create_job(conn, "build", "bookkeeping", {})["id"]
    conn.commit()
    server.fail_after = None
    with TestClient(server_module_app(home)) as second:
        assert second.get(f"/api/jobs/{job_id}").json()["status"] == "paused"
        assert second.get(f"/api/jobs/{queued}").json()["status"] == "paused"
        time.sleep(0.3)
        assert second.get(f"/api/jobs/{job_id}").json()["status"] == "paused"   # no auto-restart
        second.post(f"/api/jobs/{job_id}/resume")
        assert wait_for(second, job_id)["status"] == "done"
        assert conn.execute("SELECT COUNT(*) FROM comments").fetchone()[0] == 138


def server_module_app(home):
    return server.create_app(home)


# ---- errors are plain language, with details, never a stack trace ----------------------------

def test_api_outage_fails_the_job_with_a_plain_message_and_can_be_resumed(client, server_fake):
    server_fake.fail_after = 10
    job = run_fetch_job(client)
    assert job["status"] == "failed"
    assert "Arctic Shift" in job["error_message"] and "Resume" in job["error_message"]
    assert "failed after" in job["error_details"]
    assert "Traceback" not in json.dumps(job) and 'File "' not in json.dumps(job)
    server_fake.fail_after = None
    client.post(f"/api/jobs/{job['id']}/resume")
    assert wait_for(client, job["id"])["status"] == "done"


def test_request_errors_have_message_and_details(client, server_fake):
    cases = [
        client.post("/api/jobs", json={**FETCH, "subreddit": "not a sub!"}),
        client.post("/api/jobs", json={"kind": "fetch", "subreddit": "x1"}),
        client.post("/api/jobs", json={**FETCH, "since": "2026-13-45"}),
        client.post("/api/jobs", json={**FETCH, "max_posts": 0}),
        client.post("/api/jobs", json={"kind": "export", "subreddit": "bookkeeping"}),
        client.post("/api/jobs", json={"kind": "build", "subreddit": "bookkeeping"}),
        client.get("/api/threads/nope"),
        client.get("/api/projects/bookkeeping/threads?date_from=yesterday"),
        client.get("/api/projects/bookkeeping/chunks/..%2f..%2fconfig.yaml"),
        client.get("/api/nothing-here"),
        client.put("/api/signals?lang=xx", json={"lists": {}}),
    ]
    for reply in cases:
        body = reply.json()
        assert 400 <= reply.status_code < 500, reply.text
        assert set(body) == {"message", "details"} and len(body["message"]) > 15
        assert "Traceback" not in reply.text
    server_fake.fail_after = 0
    down = client.post("/api/estimate", json={"subreddit": "bookkeeping", "days": 7})
    assert down.status_code == 502 and "could not be estimated" in down.json()["message"]
    assert client.get("/api/jobs").json() == {"jobs": []}           # nothing was started


def test_requests_from_other_sites_are_refused(client):
    assert client.get("/api/health", headers={"origin": "https://evil.example"}).status_code == 403
    assert client.get("/api/health", headers={"host": "evil.example"}).status_code == 403
    assert client.get("/api/health", headers={"origin": "http://127.0.0.1:8765"}).status_code == 200
    assert server.HOST == "127.0.0.1"


# ---- threads, search, research pack ----------------------------------------------------------

@pytest.fixture
def seeded(client, home, cfg):
    conn = db.connect(cfg.db_path)
    db.upsert_posts(conn, [
        make_post("pain1", title="So tired of chasing invoices", author="op", score=120,
                  link_flair_text="Rant", created_utc=1_700_000_000,
                  selftext="It is a nightmare. I use a spreadsheet. I'd pay $50/month."),
        make_post("wish1", title="Is there a tool for receipts", author="b", score=5,
                  link_flair_text="Question", created_utc=1_700_090_000, selftext="Looking around."),
        make_post("promo", title="Check out my new app", author="c", score=1,
                  created_utc=1_700_180_000, selftext="giveaway inside"),
        make_post("plain", title="Hello everyone", author="d", score=50,
                  created_utc=1_700_270_000, selftext="Zebra crossing story."),
    ], cfg, comments_fetched_at=1)
    db.upsert_comments(conn, [
        make_comment("c1", "pain1", author="x", body="Have you tried Xero? Frustrating tool."),
        make_comment("c2", "pain1", parent="c1", author="op", body="Yes, switched from it."),
        make_comment("c3", "wish1", author="y", body="Receipts are annoying, zebra."),
    ], cfg)
    conn.commit()
    job = client.post("/api/jobs", json={"kind": "build", "subreddit": "TestSub"}).json()
    assert wait_for(client, job["id"])["status"] == "done"
    return conn


def titles(client, **params):
    reply = client.get("/api/projects/testsub/threads", params=params)
    assert reply.status_code == 200, reply.text
    return [item["id"] for item in reply.json()["items"]]


def test_thread_list_sorting_filters_and_search(client, seeded):
    listing = client.get("/api/projects/testsub/threads").json()
    assert listing["total"] == 4 and listing["flairs"] == ["Question", "Rant"]
    assert listing["signal_types"] == ["complaint", "wish", "workaround", "willingness_to_pay",
                                       "emotional_trigger", "switching_intent"]
    assert titles(client)[0] == "pain1"                               # default: best score first
    assert titles(client, sort="created", order="asc") == ["pain1", "wish1", "promo", "plain"]
    assert titles(client, sort="upvotes", order="desc")[:2] == ["pain1", "plain"]
    assert titles(client, sort="title", order="asc")[0] == "promo"
    assert titles(client, signal="wish") == ["wish1"]
    assert set(titles(client, signal="complaint")) == {"pain1", "wish1"}
    assert titles(client, signal="promo_suspect") == ["promo"]
    assert titles(client, flair="Rant") == ["pain1"] and set(titles(client, flair="(none)")) == {"promo", "plain"}
    assert titles(client, min_score=20) == ["pain1"]
    assert set(titles(client, date_from="2023-11-16")) == {"promo", "plain"}
    assert titles(client, date_to="2023-11-14") == ["pain1"]
    assert set(titles(client, q="zebra")) == {"wish1", "plain"}      # full text: body + comments
    assert titles(client, q="chasing invo") == ["pain1"]              # prefix on the last word
    assert titles(client, q='"); DROP TABLE threads; --') == []       # search input is safe
    assert titles(client, q="zebra", signal="complaint") == ["wish1"]
    assert len(titles(client, limit=2)) == 2 and len(titles(client, limit=2, offset=3)) == 1
    item = listing["items"][0]
    assert item["signals"] and item["upvotes"] == 120 and item["in_pack"] is False
    assert item["num_comments"] == 2 and item["op_reply_count"] == 1


def test_thread_reader_has_the_tree_and_matched_phrases(client, seeded):
    thread = client.get("/api/threads/pain1").json()
    assert thread["title"] == "So tired of chasing invoices" and thread["flair"] == "Rant"
    assert [(c["depth"], c["author"][:2]) for c in thread["comments"]] == [(0, "u_"), (1, "u_")]
    assert "nightmare" in thread["matched_signals"]["complaint"]
    assert thread["score_breakdown"]["total"] == thread["score"]
    assert thread["money_mentions"][0]["value"] == 50.0


def test_research_pack_selection_and_export_job(client, seeded, home):
    assert client.post("/api/jobs", json={"kind": "export", "subreddit": "testsub",
                                          "use_pack": True}).status_code == 400   # empty pack
    pack = client.post("/api/projects/testsub/pack", json={"add": ["wish1", "plain", "ghost"]})
    assert pack.json() == {"thread_ids": ["wish1", "plain"]}       # unknown ids are ignored
    assert client.post("/api/projects/testsub/pack", json={"remove": ["plain"]}).json() == {
        "thread_ids": ["wish1"]}
    assert titles(client, pack_only=True) == ["wish1"]
    assert client.get("/api/threads/wish1").json()["in_pack"] is True

    info = client.get("/api/projects/testsub/exports").json()
    assert not any(f["exists"] for f in info["formats"]) and info["pack_size"] == 1
    assert [p["id"] for p in info["prompts"]] == [1, 2, 3, 4, 5]
    assert "not enough evidence" in info["prompts"][4]["prompt"]

    one = client.post("/api/jobs", json={"kind": "export", "subreddit": "testsub",
                                         "formats": ["pain_candidates"]}).json()
    assert wait_for(client, one["id"])["status"] == "done"
    info = client.get("/api/projects/testsub/exports").json()
    assert [f["format"] for f in info["formats"] if f["exists"]] == ["pain_candidates"]

    packed = client.post("/api/jobs", json={"kind": "export", "subreddit": "testsub",
                                            "formats": ["chunks", "threads_md"], "use_pack": True})
    assert wait_for(client, packed.json()["id"])["status"] == "done"
    out = home / "exports" / "testsub"
    assert [p.name for p in (out / "threads_md").iterdir()] == ["wish1.md"]
    info = client.get("/api/projects/testsub/exports").json()
    assert [c["name"] for c in info["chunks"]] == ["chunk_001.md"] and info["chunks"][0]["tokens"] > 50
    chunk = client.get("/api/projects/testsub/chunks/chunk_001.md").json()
    assert "Is there a tool for receipts" in chunk["text"] and "chasing invoices" not in chunk["text"]

    everything = client.post("/api/jobs", json={"kind": "export", "subreddit": "testsub"}).json()
    assert wait_for(client, everything["id"])["status"] == "done"
    info = client.get("/api/projects/testsub/exports").json()
    assert all(f["exists"] for f in info["formats"]) and len(info["formats"]) == 6


def test_export_preview_and_compact_export_job(client, seeded, home):
    info = client.get("/api/projects/testsub/exports").json()
    assert info["comments"] == 3 and info["compact_default"] == 0 and info["compact_size"] == 40
    full = client.get("/api/projects/testsub/export-preview").json()
    assert full["compact"] == 0 and full["threads"] == 4 and full["chunks"] == 1
    assert full["comments_shown"] == full["comments_total"] == 3 and full["chunk_tokens"] > 100
    small = client.get("/api/projects/testsub/export-preview?compact=1&top=2").json()
    assert small["compact"] == 1 and small["top"] == 2 and small["comments_shown"] == 3
    assert not (home / "exports" / "testsub" / "threads.jsonl").exists()   # a preview writes nothing
    assert client.get("/api/projects/testsub/export-preview?top=0").status_code == 400

    job = client.post("/api/jobs", json={"kind": "export", "subreddit": "testsub", "compact": 1})
    done = wait_for(client, job.json()["id"])
    assert done["status"] == "done" and done["progress"]["compact"] == 1
    lines = (home / "exports" / "testsub" / "threads.jsonl").read_text("utf-8").splitlines()
    first = json.loads(lines[0])
    assert first["id"] == "pain1" and first["comments_total"] == 2 and first["comments_shown"] == 2
    assert any("compact: top 1 comments per thread" in e["line"] for e in done["log"])


def test_open_exports_folder(client, seeded, home, monkeypatch):
    opened = []
    monkeypatch.setattr(server, "open_folder", opened.append)
    reply = client.post("/api/projects/testsub/open-exports")
    assert reply.status_code == 200 and opened == [home / "exports" / "testsub"]


# ---- signals and settings --------------------------------------------------------------------

def test_signals_can_be_read_tested_and_saved(client, home):
    current = client.get("/api/signals").json()
    assert current["lang"] == "en" and len(current["categories"]) == 7
    assert "frustrating" in current["lists"]["complaint"]
    dutch = client.get("/api/signals?lang=nl").json()
    assert "frustrerend" in dutch["lists"]["complaint"]

    lists = {**current["lists"], "complaint": ["flux capacitor", " Flux  Capacitor ", ""]}
    tested = client.post("/api/signals/test", json={
        "lists": lists, "text": "My flux capacitor broke. Check out my shop."}).json()
    assert tested["matches"]["complaint"] == {"flux capacitor": 1}
    assert tested["promo_suspect"] is True and tested["total_hits"] == 2
    assert "frustrating" in client.get("/api/signals").json()["lists"]["complaint"]   # not saved yet

    saved = client.put("/api/signals", json={"lists": lists}).json()
    assert saved["lists"]["complaint"] == ["flux capacitor"]           # trimmed and de-duplicated
    assert client.get("/api/signals").json()["lists"]["complaint"] == ["flux capacitor"]
    assert "frustrerend" in client.get("/api/signals?lang=nl").json()["lists"]["complaint"]


def test_settings_rate_limit_language_and_salt(client, home, monkeypatch, tmp_path):
    pointer = tmp_path / "pointer" / "data_folder.txt"
    monkeypatch.setattr("reddit_miner.config.pointer_file", lambda: pointer)
    settings = client.get("/api/settings").json()
    assert settings["salt"] == "test-salt" and settings["data_folder"] == str(home)
    assert settings["language"] == "en"

    changed = client.put("/api/settings", json={"rate_limit_per_sec": 2.5, "language": "nl"}).json()
    assert changed["rate_limit_per_sec"] == 2.5 and changed["language"] == "nl"
    assert changed["restart_required"] is False
    cfg = load_config(home)
    assert cfg.rate_limit_per_sec == 2.5 and cfg.language == "nl" and cfg.salt == "test-salt"
    assert client.get("/api/signals").json()["lang"] == "nl"            # builds now use Dutch
    assert client.put("/api/settings", json={"rate_limit_per_sec": 0}).status_code == 422
    assert client.put("/api/settings", json={"language": "xx"}).status_code == 400

    new_salt = client.post("/api/settings/regenerate-salt").json()["salt"]
    assert new_salt != "test-salt" and len(new_salt) >= 16 and load_config(home).salt == new_salt

    target = tmp_path / "other data"
    moved = client.put("/api/settings", json={"data_folder": str(target)}).json()
    assert moved["restart_required"] is True and target.is_dir()
    assert pointer.read_text(encoding="utf-8") == str(target.resolve())
    assert client.put("/api/settings", json={"data_folder": "relative/path"}).status_code == 400


# ---- progress stream -------------------------------------------------------------------------

def test_sse_stream_reports_progress_until_the_job_ends(client, server_fake):
    server_fake.gate, server_fake.gate_after = threading.Event(), 4
    job_id = client.post("/api/jobs", json=FETCH).json()["id"]
    events = []
    threading.Timer(0.4, server_fake.gate.set).start()
    with client.stream("GET", f"/api/jobs/{job_id}/events") as stream:
        assert stream.headers["content-type"].startswith("text/event-stream")
        name = None
        for line in stream.iter_lines():
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: ") and name == "job":
                events.append(json.loads(line[6:]))
            elif line.startswith("event: end"):
                break
    assert len(events) >= 3 and events[-1]["status"] == "done"
    assert events[0]["status"] in ("queued", "running")
    percents = [e["progress"].get("percent", 0) for e in events]
    assert percents == sorted(percents) and percents[-1] == 100.0
    log = [entry["line"] for e in events for entry in e["log"]]
    assert log[-1] == "Finished" and len(log) == len(set(map(str, enumerate(log))))


def test_frontend_is_served_or_explains_how_to_build_it(client):
    reply = client.get("/")
    assert reply.status_code in (200, 503)
    assert "reddit-miner" in reply.text.lower()
