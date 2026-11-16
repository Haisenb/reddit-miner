"""Background jobs for the web UI: state in SQLite, work done by one worker thread.

A job is a fetch (optionally followed by a build), a build or an export. The worker calls the
same engine functions as the CLI. Because every state change is written to SQLite, a browser
that closes or reloads changes nothing, and jobs that were unfinished when the program stopped
come back as "paused" and resume from the engine's own checkpoints.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

from . import db
from .api import ApiError, ArcticShiftClient
from .build import build as run_build
from .config import load_config
from .export import run_export
from .fetch import ASSUMED_PAGE_SIZE, FetchInterrupted, FetchStopped, run_fetch
from .query import get_pack

ACTIVE = ("queued", "running")
LOG_KEEP = 2000   # log lines kept per job


def _row(row: sqlite3.Row) -> dict:
    job = dict(row)
    job["params"] = json.loads(job["params"] or "{}")
    job["progress"] = json.loads(job["progress"] or "{}")
    return job


def create_job(conn: sqlite3.Connection, kind: str, sub: str, params: dict) -> dict:
    now = db.now_ts()
    cur = conn.execute(
        "INSERT INTO jobs (kind, subreddit, params, status, progress, created_at, updated_at) "
        "VALUES (?, ?, ?, 'queued', '{}', ?, ?)", (kind, sub, json.dumps(params), now, now))
    conn.commit()
    return get_job(conn, cur.lastrowid)


def get_job(conn: sqlite3.Connection, job_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return _row(row) if row else None


def list_jobs(conn: sqlite3.Connection, sub: str | None = None, limit: int = 30) -> list[dict]:
    if sub:
        rows = conn.execute("SELECT * FROM jobs WHERE subreddit=? ORDER BY id DESC LIMIT ?",
                            (sub, limit))
    else:
        rows = conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,))
    return [_row(r) for r in rows]


def active_job(conn: sqlite3.Connection, sub: str) -> dict | None:
    row = conn.execute("SELECT * FROM jobs WHERE subreddit=? AND status IN ('queued','running') "
                       "ORDER BY id LIMIT 1", (sub,)).fetchone()
    return _row(row) if row else None


def read_log(conn: sqlite3.Connection, job_id: int, after_id: int = 0, limit: int = 500
             ) -> list[dict]:
    rows = conn.execute("SELECT id, ts, line FROM job_log WHERE job_id=? AND id>? ORDER BY id "
                        "LIMIT ?", (job_id, after_id, limit)).fetchall()
    return [dict(r) for r in rows]


def request_stop(conn: sqlite3.Connection, job_id: int, action: str) -> dict | None:
    """Pause or cancel. A queued job stops at once; a running one stops after its current page."""
    now = db.now_ts()
    if action == "pause":
        conn.execute("UPDATE jobs SET status='paused', control=NULL, updated_at=? "
                     "WHERE id=? AND status='queued'", (now, job_id))
    else:
        conn.execute("UPDATE jobs SET status='cancelled', control=NULL, updated_at=?, "
                     "finished_at=? WHERE id=? AND status IN ('queued', 'paused', 'failed')",
                     (now, now, job_id))
    conn.execute("UPDATE jobs SET control=?, updated_at=? WHERE id=? AND status='running'",
                 (action, now, job_id))
    conn.commit()
    return get_job(conn, job_id)


def resume_job(conn: sqlite3.Connection, job_id: int) -> dict | None:
    conn.execute("UPDATE jobs SET status='queued', control=NULL, error_message=NULL, "
                 "error_details=NULL, finished_at=NULL, updated_at=? "
                 "WHERE id=? AND status IN ('paused', 'failed')", (db.now_ts(), job_id))
    conn.commit()
    return get_job(conn, job_id)


def recover_interrupted(conn: sqlite3.Connection) -> int:
    """At start-up: whatever was queued or running when the program stopped is now paused."""
    cur = conn.execute("UPDATE jobs SET status='paused', control=NULL, updated_at=? "
                       "WHERE status IN ('queued', 'running')", (db.now_ts(),))
    conn.commit()
    return cur.rowcount


def fetch_progress(raw: dict, posts_stored: int, comments_stored: int, rate: float) -> dict:
    """Turn the engine's page counters into a percentage and an ETA."""
    pages = raw.get("pages_fetched") or 0
    est_requests = raw.get("estimated_requests")
    remaining = None
    if raw.get("phase") == "done":
        fraction, remaining = 1.0, 0
    elif raw.get("comments_mode") == "top-posts":
        post_pages = max(1, -(-(raw.get("estimated_posts") or 0) // ASSUMED_PAGE_SIZE))
        total = raw.get("threads_total") or 0
        if raw.get("phase") == "posts":
            fraction = 0.15 * min(1.0, pages / post_pages)
            remaining = max(0, (est_requests or 0) - pages) if est_requests else None
        else:
            done = raw.get("threads_done") or 0
            fraction = 0.15 + 0.85 * (done / total if total else 1.0)
            remaining = max(0, total - done)
    else:
        fraction = min(0.99, pages / est_requests) if est_requests else 0.0
        remaining = max(0, est_requests - pages) if est_requests else None
    eta = round(remaining / rate) if remaining is not None and rate > 0 else None
    return {"step": "fetch", "phase": raw.get("phase"), "percent": round(100 * fraction, 1),
            "pages_fetched": pages, "posts_stored": posts_stored,
            "comments_stored": comments_stored, "threads_done": raw.get("threads_done") or 0,
            "threads_total": raw.get("threads_total") or 0, "eta_sec": eta,
            "since_utc": raw.get("since_utc"), "until_utc": raw.get("until_utc")}


class Worker:
    """Runs queued jobs one at a time in a background thread."""

    def __init__(self, home: Path):
        self.home = Path(home)
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="reddit-miner-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 10.0) -> None:
        """Ask the worker to stop; a running fetch is paused after its current page."""
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)

    def wake(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        conn = db.connect(load_config(self.home).db_path)
        try:
            while not self._stop.is_set():
                job = self._claim(conn)
                if job is None:
                    self._wake.wait(0.5)
                    self._wake.clear()
                    continue
                self._run(conn, job)
        finally:
            conn.close()

    def _claim(self, conn: sqlite3.Connection) -> dict | None:
        row = conn.execute("SELECT id FROM jobs WHERE status='queued' ORDER BY id LIMIT 1"
                           ).fetchone()
        if row is None:
            return None
        now = db.now_ts()
        conn.execute("UPDATE jobs SET status='running', control=NULL, started_at=COALESCE("
                     "started_at, ?), updated_at=? WHERE id=? AND status='queued'",
                     (now, now, row["id"]))
        conn.commit()
        return get_job(conn, row["id"])

    def _run(self, conn: sqlite3.Connection, job: dict) -> None:
        job_id, sub, params = job["id"], job["subreddit"], job["params"]
        cfg = load_config(self.home)

        def log(line: str) -> None:
            for part in str(line).splitlines() or [""]:
                conn.execute("INSERT INTO job_log (job_id, ts, line) VALUES (?, ?, ?)",
                             (job_id, db.now_ts(), part))
            conn.execute("DELETE FROM job_log WHERE job_id=? AND id <= (SELECT MAX(id) FROM "
                         "job_log WHERE job_id=?) - ?", (job_id, job_id, LOG_KEEP))
            conn.commit()

        def set_progress(progress: dict) -> None:
            conn.execute("UPDATE jobs SET progress=?, updated_at=? WHERE id=?",
                         (json.dumps(progress), db.now_ts(), job_id))
            conn.commit()

        def finish(status: str, message: str | None = None, details: str | None = None) -> None:
            now = db.now_ts()
            conn.execute("UPDATE jobs SET status=?, control=NULL, error_message=?, "
                         "error_details=?, updated_at=?, finished_at=? WHERE id=?",
                         (status, message, details, now,
                          None if status == "paused" else now, job_id))
            conn.commit()

        def control() -> str | None:
            if self._stop.is_set():
                return "pause"
            return conn.execute("SELECT control FROM jobs WHERE id=?", (job_id,)).fetchone()[0]

        def on_fetch_progress(raw: dict) -> None:
            posts = conn.execute("SELECT COUNT(*) FROM posts WHERE subreddit=? AND created_utc>=? "
                                 "AND created_utc<?", (sub, raw["since_utc"], raw["until_utc"])
                                 ).fetchone()[0]
            comments = conn.execute("SELECT COUNT(*) FROM comments WHERE subreddit=?",
                                    (sub,)).fetchone()[0]
            set_progress(fetch_progress(raw, posts, comments, cfg.rate_limit_per_sec))

        try:
            if job["kind"] == "fetch":
                log(f"Starting fetch of r/{sub}")
                client = ArcticShiftClient(cfg)
                try:
                    run_fetch(conn, cfg, client, sub, days=params.get("days"),
                              since=params.get("since"), until=params.get("until"),
                              min_post_score=params.get("min_post_score"),
                              max_posts=params.get("max_posts") or 2000,
                              comments_mode=params.get("comments_mode") or "top-posts",
                              yes=bool(params.get("yes")), echo=log,
                              keep_mod_removed=bool(params.get("keep_mod_removed")),
                              progress=on_fetch_progress, should_stop=lambda: bool(control()))
                finally:
                    client.close()
                progress = get_job(conn, job_id)["progress"]
                set_progress({**progress, "step": "build", "percent": 100.0, "eta_sec": 0})
                log("Building threads")
                run_build(conn, cfg, sub, cfg.language, log)
                set_progress({**get_job(conn, job_id)["progress"], "step": "done"})
            elif job["kind"] == "build":
                set_progress({"step": "build", "percent": 0})
                run_build(conn, cfg, sub, params.get("lang") or cfg.language, log)
                set_progress({"step": "done", "percent": 100.0})
            elif job["kind"] == "export":
                set_progress({"step": "export", "percent": 0})
                formats = set(params["formats"]) if params.get("formats") else None
                pack = get_pack(conn, sub) if params.get("use_pack") else None
                result = run_export(conn, cfg, sub, float(params.get("min_score") or 0),
                                    int(params.get("top") or 100), log, formats=formats,
                                    thread_ids=pack, compact=params.get("compact"))
                set_progress({"step": "done", "percent": 100.0, "threads": result["threads"],
                              "top": result["top"], "formats": result["formats"],
                              "compact": result["compact"]})
            else:
                raise ValueError(f"unknown job kind: {job['kind']}")
            log("Finished")
            finish("done")
        except FetchInterrupted:
            conn.rollback()
            status = "cancelled" if control() == "cancel" else "paused"
            log("Cancelled. Data downloaded so far is kept." if status == "cancelled"
                else "Paused. Progress is saved; resume to continue where it stopped.")
            finish(status)
        except FetchStopped as exc:
            conn.rollback()
            log(str(exc))
            finish("failed", "This run is larger than 2 hours, or its size could not be "
                             "estimated. Confirm the long run or tighten the filters.", str(exc))
        except ApiError as exc:
            conn.rollback()
            log(f"Stopped: {exc}")
            finish("failed", "The Reddit archive (Arctic Shift) is not responding right now. "
                             "Your progress is saved. Wait a few minutes and press Resume.",
                   str(exc))
        except Exception as exc:   # noqa: BLE001 - any failure must end as a readable job state
            conn.rollback()
            log(f"Stopped: {exc.__class__.__name__}: {exc}")
            finish("failed", "Something went wrong while running this job. Your data is safe; "
                             "you can try again.", f"{exc.__class__.__name__}: {exc}")
