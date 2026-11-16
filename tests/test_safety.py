"""Job queue clarity, a worker that survives errors, and one server per data folder."""

from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from reddit_miner import db, jobs, server
from reddit_miner.cli import app as cli_app

from conftest import SINCE_ARG, UNTIL_ARG, make_post

FETCH = {"kind": "fetch", "subreddit": "r/Bookkeeping", "since": SINCE_ARG, "until": UNTIL_ARG}


@pytest.fixture
def client(home, server):
    with TestClient(globals()["server_module"].create_app(home)) as test_client:
        yield test_client


server_module = server


@pytest.fixture
def fake(server):      # the fake Arctic Shift API (the `server` fixture from conftest)
    return server


def wait_for(client, job_id, statuses=("done", "failed", "paused", "cancelled"), timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in statuses:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} still {job['status']}")


def seed_other_projects(cfg):
    conn = db.connect(cfg.db_path)
    db.upsert_posts(conn, [make_post("a1", subreddit="Alpha"), make_post("b1", subreddit="Beta")],
                    cfg, comments_fetched_at=1)
    conn.commit()
    conn.close()


# ---- queue position and what a job is waiting for ---------------------------------------------

def test_waiting_job_says_what_it_waits_for_and_its_position(client, fake, cfg):
    seed_other_projects(cfg)
    fake.gate, fake.gate_after = threading.Event(), 4
    first = client.post("/api/jobs", json=FETCH).json()
    deadline = time.time() + 10
    while len(fake.requests) < 4 and time.time() < deadline:
        time.sleep(0.02)
    second = client.post("/api/jobs", json={"kind": "build", "subreddit": "alpha"}).json()
    third = client.post("/api/jobs", json={"kind": "build", "subreddit": "beta"}).json()

    running = client.get(f"/api/jobs/{first['id']}").json()
    assert running["status"] == "running" and running["queue"] is None
    waiting = client.get(f"/api/jobs/{second['id']}").json()
    assert waiting["status"] == "queued"
    assert waiting["queue"] == {"position": 1, "jobs_ahead": 1, "waiting_for": {
        "id": first["id"], "kind": "fetch", "subreddit": "bookkeeping"}}
    last = client.get(f"/api/jobs/{third['id']}").json()
    assert last["queue"]["position"] == 2 and last["queue"]["jobs_ahead"] == 2
    assert last["queue"]["waiting_for"]["id"] == first["id"]
    listed = client.get("/api/jobs?subreddit=beta").json()["jobs"][0]
    assert listed["queue"]["position"] == 2

    fake.gate.set()
    for job in (first, second, third):
        done = wait_for(client, job["id"])
        assert done["status"] == "done" and done["queue"] is None


def test_queue_info_without_a_running_job(conn, cfg):
    first = jobs.create_job(conn, "build", "alpha", {})
    second = jobs.create_job(conn, "build", "beta", {})
    assert jobs.get_job(conn, first["id"])["queue"] == {"position": 1, "jobs_ahead": 0,
                                                       "waiting_for": None}
    assert jobs.get_job(conn, second["id"])["queue"]["waiting_for"]["subreddit"] == "alpha"


# ---- one failing turn never kills the worker --------------------------------------------------

def test_worker_survives_an_unexpected_error_and_fails_only_that_job(client, fake, cfg, monkeypatch):
    seed_other_projects(cfg)
    real_run = jobs.Worker._run
    calls = {"n": 0}

    def flaky_run(self, conn, job):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("disk on fire")       # outside the job's own error handling
        return real_run(self, conn, job)

    monkeypatch.setattr(jobs.Worker, "_run", flaky_run)
    broken = client.post("/api/jobs", json={"kind": "build", "subreddit": "alpha"}).json()
    failed = wait_for(client, broken["id"])
    assert failed["status"] == "failed"
    assert "unexpected problem" in failed["error_message"] and "Resume" in failed["error_message"]
    assert failed["error_details"] == "RuntimeError: disk on fire"       # behind "Show details"
    assert "Traceback" not in str(failed)
    assert failed["log"][-1]["line"] == "Stopped: RuntimeError: disk on fire"

    worker = client.app.state.worker
    assert worker._thread.is_alive()                                      # still running
    healthy = client.post("/api/jobs", json={"kind": "build", "subreddit": "beta"}).json()
    assert wait_for(client, healthy["id"])["status"] == "done"
    client.post(f"/api/jobs/{broken['id']}/resume")                       # and the failed one retries
    assert wait_for(client, broken["id"])["status"] == "done"


def test_worker_survives_errors_while_picking_the_next_job(client, cfg, monkeypatch):
    seed_other_projects(cfg)
    real_claim = jobs.Worker._claim
    calls = {"n": 0}

    def flaky_claim(self, conn):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise OSError("database is locked")
        return real_claim(self, conn)

    monkeypatch.setattr(jobs.Worker, "_claim", flaky_claim)
    job = client.post("/api/jobs", json={"kind": "build", "subreddit": "alpha"}).json()
    assert wait_for(client, job["id"])["status"] == "done"
    assert calls["n"] > 2 and client.app.state.worker._thread.is_alive()


# ---- one server per data folder ---------------------------------------------------------------

def test_lock_refuses_a_second_holder_and_is_released(tmp_path):
    first = server.DataFolderLock(tmp_path, "http://127.0.0.1:8765")
    with pytest.raises(server.AlreadyRunning) as refused:
        server.DataFolderLock(tmp_path, "http://127.0.0.1:9999")
    message = str(refused.value)
    assert "already running on this data folder" in message and str(tmp_path) in message
    assert "http://127.0.0.1:8765" in message and "close the other reddit-miner" in message
    first.release()
    again = server.DataFolderLock(tmp_path, "http://127.0.0.1:9999")       # free again
    again.release()
    again.release()                                                        # harmless twice
    server.DataFolderLock(tmp_path / "other").release()                    # other folders are free


def test_second_app_on_the_same_data_folder_does_not_start(home, server):
    with TestClient(server_module.create_app(home)) as first:
        assert first.get("/api/health").status_code == 200
        with pytest.raises(server_module.AlreadyRunning):
            with TestClient(server_module.create_app(home)):
                pass
        assert first.get("/api/health").status_code == 200                 # the first is unharmed
    with TestClient(server_module.create_app(home)) as later:              # after it stopped: fine
        assert later.get("/api/health").status_code == 200


def test_ui_command_refuses_to_start_twice_with_a_clear_message(home, monkeypatch):
    started = []
    monkeypatch.setattr("uvicorn.run", lambda *a, **k: started.append(k))
    held = server.DataFolderLock(home, "http://127.0.0.1:8765")
    try:
        result = CliRunner().invoke(cli_app, ["ui", "--no-browser", "--port", "8799"])
    finally:
        held.release()
    assert result.exit_code == 1 and started == []
    assert "reddit-miner is already running on this data folder" in result.output
    assert "http://127.0.0.1:8765" in result.output and "Traceback" not in result.output

    result = CliRunner().invoke(cli_app, ["ui", "--no-browser", "--port", "8799"])
    assert result.exit_code == 0 and len(started) == 1                     # lock was free again
    server.DataFolderLock(home).release()                                  # and released after
