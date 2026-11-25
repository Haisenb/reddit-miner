"""Local web UI backend: a thin FastAPI layer over the engine. Binds to 127.0.0.1 only."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sqlite3
import subprocess
import sys
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional
from urllib.parse import urlsplit

import yaml
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, db, fetch_thread, jobs, query
from .api import ApiError, ArcticShiftClient
from .config import (home_dir, load_config, parse_subreddit, regenerate_salt, set_data_folder,
                     update_config)
from .export import COMPACT_DEFAULT, FORMATS, compact_default, est_tokens, preview_export
from .fetch import MAX_UNATTENDED_SEC, coverage, dates_to_window, days_to_window, estimate
from .prompts import prompt_lenses
from .signals import CATEGORIES, Signals, signals_path
from .stats import compute_stats
from .analysis import runner as analysis
from .llm import keys as ai_keys
from .llm import pricing as ai_pricing
from .llm import service as ai_service
from .llm.presets import PRESETS as AI_PRESETS
from .llm.provider import LLMError
from .thread_url import ThreadUrlError, resolve as resolve_thread_url

HOST = "127.0.0.1"          # never anything else: this app is local-only
DEFAULT_PORT = 8765
WEB_DIR = Path(__file__).parent / "web"
LOCAL_HOSTS = {"127.0.0.1", "localhost"}
EXPORT_FILES = {"threads_jsonl": "threads.jsonl", "threads_md": "threads_md", "chunks": "chunks",
                "pain_candidates": "pain_candidates.csv", "prompts": "research_pack/PROMPTS.md",
                "stats": "stats.json"}
LANGUAGES = ("en", "nl")


class AlreadyRunning(Exception):
    """Another reddit-miner is already serving this data folder."""


class DataFolderLock:
    """An operating-system lock on <data folder>/reddit_miner.lock.

    It is released automatically if the program dies, so a stale file never blocks a start.
    """

    def __init__(self, home: Path, url: str = ""):
        self.path = Path(home) / "reddit_miner.lock"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = open(self.path, "a+b")
        try:
            self._lock()
        except OSError:
            other = self._read()
            self._file.close()
            where = f" It is open at {other}." if other else ""
            raise AlreadyRunning(
                f"reddit-miner is already running on this data folder ({home}).{where} "
                "Use that window, or close the other reddit-miner first.") from None
        self._file.seek(0)
        self._file.truncate()
        self._file.write(url.encode("utf-8"))
        self._file.flush()

    def _read(self) -> str:
        try:
            return self.path.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    def _lock(self) -> None:
        if sys.platform == "win32":
            import msvcrt
            self._file.seek(1 << 20)      # lock a byte far past the text so it stays readable
            msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

    def release(self) -> None:
        if self._file.closed:
            return
        try:
            if sys.platform == "win32":
                import msvcrt
                self._file.seek(1 << 20)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self._file.close()


class UserError(Exception):
    """An error with a plain-language message for the UI, plus optional technical details."""

    def __init__(self, message: str, details: str | None = None, status: int = 400):
        super().__init__(message)
        self.message, self.details, self.status = message, details, status


class FetchRequest(BaseModel):
    subreddit: str
    days: Optional[int] = Field(None, ge=1, le=3650)
    since: Optional[str] = None
    until: Optional[str] = None
    comments_mode: str = "top-posts"
    min_post_score: Optional[int] = None
    max_posts: int = Field(2000, ge=1, le=1_000_000)
    keep_mod_removed: bool = False
    max_comments_per_post: int = Field(1000, ge=0, le=10_000_000)   # 0 = no cap
    yes: bool = False


class JobRequest(FetchRequest):
    kind: str = "fetch"
    formats: Optional[list[str]] = None
    min_score: float = 0
    top: int = Field(100, ge=1, le=100_000)
    use_pack: bool = False
    compact: Optional[int] = Field(None, ge=0, le=100_000)   # None = automatic, 0 = full


class ThreadFetchRequest(BaseModel):
    url: str
    max_comments_per_post: int = Field(fetch_thread.DEFAULT_MAX_COMMENTS, ge=0, le=10_000_000)


class AISettingsBody(BaseModel):
    provider: Optional[str] = None
    base_url: Optional[str] = None
    slots: Optional[dict[str, Optional[str]]] = None
    models: Optional[dict[str, dict]] = None
    parallel_batches: Optional[int] = None
    budget_usd: Optional[float] = None
    skip_low_value: Optional[bool] = None


class AIKeyBody(BaseModel):
    provider: str
    key: str


class ScanBody(BaseModel):
    situation: Optional[str] = Field(None, max_length=4000)
    budget_usd: Optional[float] = Field(None, gt=0, le=100)


class GoalBody(BaseModel):
    option_id: Optional[str] = None
    goal: Optional[str] = Field(None, max_length=2000)
    situation: Optional[str] = Field(None, max_length=4000)
    skip_low_value: Optional[bool] = None


class BudgetBody(BaseModel):
    budget_usd: float = Field(..., gt=0, le=100)


class AITestBody(BaseModel):
    slot: str = "scan"


class PackChange(BaseModel):
    add: list[str] = []
    remove: list[str] = []


class SignalsBody(BaseModel):
    lists: dict[str, list[str]]


class SignalsTest(BaseModel):
    lists: dict[str, list[str]]
    text: str


class SettingsBody(BaseModel):
    rate_limit_per_sec: Optional[float] = Field(None, gt=0, le=20)
    language: Optional[str] = None
    data_folder: Optional[str] = None


def create_app(home: Path | None = None, start_worker: bool = True,
               lock: DataFolderLock | None = None) -> FastAPI:
    """The app for one data folder. Only one running app may use a data folder at a time: it
    takes the folder's lock at start-up (unless the caller already holds it and passes it)."""
    home = Path(home) if home else home_dir()
    worker = jobs.Worker(home)

    @contextmanager
    def database() -> Iterator[sqlite3.Connection]:
        conn = db.connect(load_config(home).db_path, check_same_thread=False)
        try:
            yield conn
        finally:
            conn.close()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        held = lock or DataFolderLock(home)   # raises AlreadyRunning for a second server
        try:
            with database() as conn:
                jobs.recover_interrupted(conn)   # unfinished jobs from last time show as paused
            if start_worker:
                worker.start()
            yield
            worker.stop()
        finally:
            if lock is None:
                held.release()

    app = FastAPI(title="reddit-miner", version=__version__, lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.worker = worker
    app.state.home = home

    # ---- errors: always {message, details}, never a stack trace -----------------------------

    def error(status: int, message: str, details: str | None = None) -> JSONResponse:
        return JSONResponse({"message": message, "details": details}, status_code=status)

    @app.exception_handler(UserError)
    async def on_user_error(request: Request, exc: UserError):
        return error(exc.status, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def on_invalid(request: Request, exc: RequestValidationError):
        details = "; ".join(f"{'.'.join(str(p) for p in e['loc'][1:])}: {e['msg']}"
                            for e in exc.errors())
        return error(422, "Some of the values entered are not valid.", details)

    @app.exception_handler(Exception)
    async def on_crash(request: Request, exc: Exception):
        return error(500, "Something went wrong inside reddit-miner. Your data is safe.",
                     f"{exc.__class__.__name__}: {exc}")

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        """Refuse requests that did not come from this machine's own UI."""
        host = (request.headers.get("host") or "").rsplit(":", 1)[0]
        origin = request.headers.get("origin")
        if host not in LOCAL_HOSTS | {"testserver"} or (
                origin and urlsplit(origin).hostname not in LOCAL_HOSTS | {"testserver"}):
            return error(403, "reddit-miner only accepts requests from this computer.")
        return await call_next(request)

    def sub_of(value: str) -> str:
        try:
            return parse_subreddit(value)
        except ValueError:
            raise UserError("That is not a valid subreddit name. Use letters, numbers and "
                            "underscores, for example r/Bookkeeping.", value) from None

    def window_of(body: FetchRequest) -> tuple[int, int]:
        if (body.days is None) == (body.since is None):
            raise UserError("Choose a date range: either a number of days or a start date.")
        try:
            if body.days is not None:
                return days_to_window(body.days, db.now_ts())
            return dates_to_window(body.since, body.until, db.now_ts())
        except ValueError as exc:
            raise UserError("That date range is not valid. The start must be before the end "
                            "and not in the future.", str(exc)) from None

    def job_view(job: dict) -> dict:
        return {k: job[k] for k in ("id", "kind", "subreddit", "params", "status", "control",
                                    "progress", "error_message", "error_details", "created_at",
                                    "started_at", "finished_at", "updated_at")} | {
                                        "queue": job.get("queue")}

    # ---- general ---------------------------------------------------------------------------

    @app.get("/api/health")
    def health():
        return {"app": "reddit-miner", "version": __version__, "data_folder": str(home)}

    @app.get("/api/projects")
    def projects():
        with database() as conn:
            items = query.list_projects(conn)
            for item in items:
                latest = jobs.list_jobs(conn, item["subreddit"], limit=1)
                item["last_job"] = job_view(latest[0]) if latest else None
            return {"projects": items}

    @app.post("/api/estimate")
    def estimate_run(body: FetchRequest):
        sub = sub_of(body.subreddit)
        if body.comments_mode not in ("all", "top-posts"):
            raise UserError("Comment mode must be 'Top posts only' or 'All comments'.")
        since, until = window_of(body)
        cfg = load_config(home)
        client = ArcticShiftClient(cfg)
        try:
            est = estimate(client, sub, since, until, body.comments_mode, body.max_posts,
                           cfg.rate_limit_per_sec, body.max_comments_per_post)
        except ApiError as exc:
            raise UserError("The Reddit archive (Arctic Shift) did not answer, so the size of "
                            "this run could not be estimated. Try again in a minute.",
                            str(exc), status=502) from None
        finally:
            client.close()
        return {**est, "subreddit": sub, "since_utc": since, "until_utc": until,
                "over_limit": est["seconds"] > MAX_UNATTENDED_SEC,
                "limit_seconds": MAX_UNATTENDED_SEC}

    # ---- jobs ------------------------------------------------------------------------------

    @app.post("/api/jobs")
    def start_job(body: JobRequest):
        sub = sub_of(body.subreddit)
        with database() as conn:
            running = jobs.active_job(conn, sub)
            if running:
                raise UserError(f"r/{sub} already has a job in progress. Wait for it to finish, "
                                "or pause or cancel it first.", f"job {running['id']}", 409)
            if body.kind == "fetch":
                if body.comments_mode not in ("all", "top-posts"):
                    raise UserError("Comment mode must be 'Top posts only' or 'All comments'.")
                window_of(body)
                params = body.model_dump(include={"days", "since", "until", "comments_mode",
                                                  "min_post_score", "max_posts",
                                                  "keep_mod_removed", "yes",
                                                  "max_comments_per_post"})
            elif body.kind == "build":
                if not conn.execute("SELECT 1 FROM posts WHERE subreddit=? LIMIT 1",
                                    (sub,)).fetchone():
                    raise UserError(f"There is no downloaded data for r/{sub} yet. "
                                    "Start a run first.")
                params = {}
            elif body.kind == "export":
                if not conn.execute("SELECT 1 FROM threads WHERE subreddit=? LIMIT 1",
                                    (sub,)).fetchone():
                    raise UserError(f"r/{sub} has no threads yet. Run a fetch first, then "
                                    "export.")
                unknown = set(body.formats or []) - set(FORMATS)
                if unknown:
                    raise UserError("Unknown export format.", ", ".join(sorted(unknown)))
                if body.use_pack and not query.get_pack(conn, sub):
                    raise UserError("The research pack is empty. Tick some threads on the "
                                    "Threads screen first.")
                params = body.model_dump(include={"formats", "min_score", "top", "use_pack",
                                                  "compact"})
            else:
                raise UserError("Unknown kind of job.", body.kind)
            job = jobs.create_job(conn, body.kind, sub, params)
        worker.wake()
        return job_view(job)

    @app.get("/api/jobs")
    def job_list(subreddit: str = ""):
        with database() as conn:
            found = jobs.list_jobs(conn, sub_of(subreddit) if subreddit else None)
            return {"jobs": [job_view(j) for j in found]}

    def load_job(conn: sqlite3.Connection, job_id: int) -> dict:
        job = jobs.get_job(conn, job_id)
        if job is None:
            raise UserError("That job no longer exists.", f"job {job_id}", 404)
        return job

    @app.get("/api/jobs/{job_id}")
    def job_detail(job_id: int, after: int = 0):
        with database() as conn:
            job = load_job(conn, job_id)
            return {**job_view(job), "log": jobs.read_log(conn, job_id, after)}

    @app.post("/api/jobs/{job_id}/{action}")
    def job_action(job_id: int, action: str):
        if action not in ("pause", "resume", "cancel"):
            raise UserError("Unknown action.", action, 404)
        with database() as conn:
            load_job(conn, job_id)
            if action == "resume":
                job = jobs.resume_job(conn, job_id)
            else:
                job = jobs.request_stop(conn, job_id, action)
        worker.wake()
        return job_view(job)

    @app.get("/api/jobs/{job_id}/events")
    async def job_events(job_id: int, request: Request):
        """Server-sent events: the job's state and new log lines, about twice a second."""
        with database() as conn:
            load_job(conn, job_id)

        async def stream():
            last_log, last_sent = 0, None
            with database() as conn:
                while True:
                    job = jobs.get_job(conn, job_id)
                    if job is None:
                        break
                    lines = jobs.read_log(conn, job_id, last_log)
                    if lines:
                        last_log = lines[-1]["id"]
                    payload = json.dumps({**job_view(job), "log": lines})
                    if payload != last_sent:
                        last_sent = payload
                        yield f"event: job\ndata: {payload}\n\n"
                    else:
                        yield ": keep-alive\n\n"
                    if job["status"] not in ("queued", "running") or \
                            await request.is_disconnected():
                        break
                    await asyncio.sleep(0.5)
            yield "event: end\ndata: {}\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ---- one project -----------------------------------------------------------------------

    @app.get("/api/projects/{subreddit}/coverage")
    def project_coverage(subreddit: str):
        sub = sub_of(subreddit)
        with database() as conn:
            state = conn.execute("SELECT since_utc, until_utc FROM fetch_state WHERE subreddit=?",
                                 (sub,)).fetchone()
            span = conn.execute("SELECT MIN(created_utc), MAX(created_utc) FROM posts WHERE "
                                "subreddit=?", (sub,)).fetchone()
            if state:
                since, until = state["since_utc"], state["until_utc"]
            elif span[0] is not None:
                since, until = span[0], span[1] + 1
            else:
                return {"available": False}
            return {"available": True, **coverage(conn, sub, since, until)}

    @app.get("/api/projects/{subreddit}/stats")
    def project_stats(subreddit: str):
        with database() as conn:
            return compute_stats(conn, sub_of(subreddit))

    @app.get("/api/projects/{subreddit}/threads")
    def project_threads(subreddit: str, q: str = "", signal: str = "",
                        min_score: Optional[float] = None, flair: str = "",
                        date_from: str = "", date_to: str = "", pack_only: bool = False,
                        sort: str = "score", order: str = "desc", limit: int = 50,
                        offset: int = 0):
        sub = sub_of(subreddit)

        def day(text: str, add_days: int = 0) -> int | None:
            if not text:
                return None
            try:
                parsed = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError:
                raise UserError("Dates must look like 2026-10-31.", text) from None
            return int(parsed.timestamp()) + add_days * 86400

        with database() as conn:
            result = query.list_threads(
                conn, sub, q=q, signal=signal, min_score=min_score, flair=flair,
                date_from=day(date_from), date_to=day(date_to, 1), pack_only=pack_only,
                sort=sort, order=order, limit=limit, offset=offset)
            return {**result, "flairs": query.list_flairs(conn, sub),
                    "pack": query.get_pack(conn, sub),
                    "signal_types": [c for c in CATEGORIES if c != "noise_filter"]}

    @app.get("/api/threads/{thread_id}")
    def thread_detail(thread_id: str):
        with database() as conn:
            thread = query.get_thread(conn, thread_id)
        if thread is None:
            raise UserError("That thread is no longer in the database. It may have been "
                            "rebuilt; reload the list.", thread_id, 404)
        return thread

    @app.get("/api/projects/{subreddit}/pack")
    def pack_get(subreddit: str):
        with database() as conn:
            return {"thread_ids": query.get_pack(conn, sub_of(subreddit))}

    @app.post("/api/projects/{subreddit}/pack")
    def pack_change(subreddit: str, body: PackChange):
        with database() as conn:
            return {"thread_ids": query.set_pack(conn, sub_of(subreddit), body.add, body.remove)}

    # ---- thread mode -----------------------------------------------------------------------

    def post_id_of(value: str) -> str:
        value = (value or "").strip().lower()
        if not value.isalnum() or len(value) > 16:
            raise UserError("That is not a Reddit post id.", value, 404)
        return value

    @app.post("/api/thread/fetch")
    def thread_fetch_start(body: ThreadFetchRequest):
        try:
            ref = resolve_thread_url(body.url)
        except ThreadUrlError as exc:
            raise UserError(str(exc), body.url) from None
        cfg = load_config(home)
        client = ArcticShiftClient(cfg)
        try:
            raw = client.post_by_id(ref.post_id)
        except ApiError as exc:
            raise UserError("The Reddit archive (Arctic Shift) did not answer. Try again in a "
                            "minute.", str(exc), status=502) from None
        finally:
            client.close()
        if raw is None:
            raise UserError("This post is not in the Arctic Shift archive (yet). Posts younger "
                            "than about 3 days may still be missing; check the address or try "
                            "again later.", f"post id {ref.post_id}", 404)
        sub = str(raw.get("subreddit") or ref.subreddit or "").lower()
        with database() as conn:
            running = jobs.active_thread_job(conn, ref.post_id)
            if running:
                return {"job": job_view(running), "post_id": ref.post_id, "subreddit": sub,
                        "title": raw.get("title") or ""}
            job = jobs.create_job(conn, "thread_fetch", sub, {
                "post_id": ref.post_id, "url": body.url.strip(),
                "max_comments_per_post": body.max_comments_per_post})
        worker.wake()
        return {"job": job_view(job), "post_id": ref.post_id, "subreddit": sub,
                "title": raw.get("title") or ""}

    @app.get("/api/thread/{post_id}")
    def thread_info(post_id: str):
        post_id = post_id_of(post_id)
        with database() as conn:
            info = fetch_thread.summary(conn, post_id)
            found = jobs.list_thread_jobs(conn, post_id, limit=20)
        latest_fetch = next((j for j in found if j["kind"] == "thread_fetch"), None)
        if info is None and latest_fetch is None:
            raise UserError("That post has not been downloaded yet. Paste its address and press "
                            "Fetch.", post_id, 404)
        thread_md = None
        if info is not None:
            for m in info["media"]:
                m["src"] = (f"/api/thread/{post_id}/media/{m['position']}"
                            if m["status"] == "ok" else None)
            path = fetch_thread.thread_dir(load_config(home), info["post"]["subreddit"],
                                           post_id) / "thread.md"
            thread_md = str(path) if path.is_file() else None
        with database() as conn:
            past = [analysis_view(conn, a) for a in analysis.list_for_post(conn, post_id)]
        return {"post_id": post_id, "info": info, "thread_md": thread_md,
                "fetch_job": job_view(latest_fetch) if latest_fetch else None,
                "jobs": [job_view(j) for j in found], "analyses": past}

    # ---- thread mode: analyses ------------------------------------------------------------

    def analysis_view(conn: sqlite3.Connection, a: dict) -> dict:
        found = jobs.analysis_jobs(conn, a["id"])
        scan_job = next((j for j in found if j["kind"] == "thread_scan"), None)
        analyze_job = next((j for j in found if j["kind"] == "thread_analyze"), None)
        latest = found[0] if found else None
        return {**a, "scan_job": job_view(scan_job) if scan_job else None,
                "analyze_job": job_view(analyze_job) if analyze_job else None,
                "job": job_view(latest) if latest else None}

    def load_analysis(conn: sqlite3.Connection, analysis_id: int) -> dict:
        a = analysis.get(conn, analysis_id)
        if a is None:
            raise UserError("That analysis does not exist.", str(analysis_id), 404)
        return a

    def analysis_error(exc: Exception) -> UserError:
        if isinstance(exc, analysis.AnalysisError):
            return UserError(exc.message, exc.details)
        return UserError(str(exc))

    @app.get("/api/thread/{post_id}/scan-estimate")
    def thread_scan_estimate(post_id: str, situation: str = ""):
        post_id = post_id_of(post_id)
        with database() as conn:
            return analysis.scan_estimate(conn, home, post_id, situation or None)

    @app.post("/api/thread/{post_id}/scan")
    def thread_scan_start(post_id: str, body: ScanBody):
        post_id = post_id_of(post_id)
        with database() as conn:
            busy = jobs.active_thread_job(conn, post_id)
            if busy:
                raise UserError("This post already has a job in progress. Wait for it to "
                                "finish, or pause or cancel it first.", f"job {busy['id']}", 409)
            try:
                a = analysis.create(conn, home, post_id, budget=body.budget_usd,
                                    situation=body.situation)
            except analysis.AnalysisError as exc:
                raise analysis_error(exc) from None
            sub = conn.execute("SELECT subreddit FROM posts WHERE id=?",
                               (post_id,)).fetchone()["subreddit"]
            jobs.create_job(conn, "thread_scan", sub, {"post_id": post_id,
                                                       "analysis_id": a["id"]})
            view = analysis_view(conn, a)
        worker.wake()
        return view

    @app.get("/api/analyses/{analysis_id}")
    def analysis_detail(analysis_id: int):
        with database() as conn:
            return analysis_view(conn, load_analysis(conn, analysis_id))

    @app.get("/api/analyses/{analysis_id}/estimate")
    def analysis_estimate(analysis_id: int, skip_low_value: Optional[bool] = None):
        with database() as conn:
            load_analysis(conn, analysis_id)
            try:
                return analysis.label_estimate(conn, home, analysis_id, skip_low_value)
            except analysis.AnalysisError as exc:
                raise analysis_error(exc) from None

    @app.post("/api/analyses/{analysis_id}/goal")
    def analysis_goal(analysis_id: int, body: GoalBody):
        with database() as conn:
            a = load_analysis(conn, analysis_id)
            if jobs.active_thread_job(conn, a["post_id"]):
                raise UserError("This post already has a job in progress.", None, 409)
            try:
                a = analysis.set_goal(conn, analysis_id, option_id=body.option_id,
                                      text=body.goal, situation=body.situation,
                                      skip_low_value=body.skip_low_value)
            except analysis.AnalysisError as exc:
                raise analysis_error(exc) from None
            now = db.now_ts()
            conn.execute("UPDATE jobs SET status='done', finished_at=?, updated_at=? WHERE "
                         "kind='thread_scan' AND status='awaiting_input' AND "
                         "json_extract(params, '$.analysis_id')=?", (now, now, analysis_id))
            conn.commit()
            sub = conn.execute("SELECT subreddit FROM posts WHERE id=?",
                               (a["post_id"],)).fetchone()["subreddit"]
            jobs.create_job(conn, "thread_analyze", sub, {"post_id": a["post_id"],
                                                          "analysis_id": analysis_id})
            view = analysis_view(conn, a)
        worker.wake()
        return view

    @app.post("/api/analyses/{analysis_id}/budget")
    def analysis_budget(analysis_id: int, body: BudgetBody):
        with database() as conn:
            load_analysis(conn, analysis_id)
            try:
                a = analysis.set_budget(conn, analysis_id, body.budget_usd)
            except analysis.AnalysisError as exc:
                raise analysis_error(exc) from None
            return analysis_view(conn, a)

    @app.get("/api/analyses/{analysis_id}/report")
    def analysis_report(analysis_id: int):
        from .analysis import report as report_mod
        with database() as conn:
            a = load_analysis(conn, analysis_id)
            report = analysis.get_report(conn, analysis_id)
            if report is None:
                raise UserError("This analysis has no report yet.", a["status"], 404)
            rows = analysis.labels(conn, home, analysis_id)
        return {"report": report, "markdown": report_mod.render_markdown(report),
                "llm_copy": report_mod.render_llm_copy(report, rows),
                "export_dir": str(report_mod.export_dir(load_config(home), report))}

    @app.post("/api/analyses/{analysis_id}/change-goal")
    def analysis_change_goal(analysis_id: int, body: GoalBody):
        """A new analysis with the same scan and labels and a new goal: only the answer is
        paid for."""
        with database() as conn:
            a = load_analysis(conn, analysis_id)
            if jobs.active_thread_job(conn, a["post_id"]):
                raise UserError("This post already has a job in progress.", None, 409)
            try:
                new = analysis.change_goal(conn, analysis_id, option_id=body.option_id,
                                           text=body.goal, situation=body.situation)
            except analysis.AnalysisError as exc:
                raise analysis_error(exc) from None
            sub = conn.execute("SELECT subreddit FROM posts WHERE id=?",
                               (a["post_id"],)).fetchone()["subreddit"]
            jobs.create_job(conn, "thread_analyze", sub, {"post_id": a["post_id"],
                                                          "analysis_id": new["id"]})
            view = analysis_view(conn, new)
        worker.wake()
        return view

    @app.post("/api/analyses/{analysis_id}/export")
    def analysis_export(analysis_id: int, open_folder_after: bool = True):
        with database() as conn:
            load_analysis(conn, analysis_id)
            try:
                out = analysis.export(conn, home, analysis_id)
            except analysis.AnalysisError as exc:
                raise analysis_error(exc) from None
        if open_folder_after:
            open_folder(out)
        return {"dir": str(out), "files": sorted(f.name for f in out.iterdir())}

    @app.get("/api/analyses/{analysis_id}/labels")
    def analysis_labels(analysis_id: int):
        with database() as conn:
            load_analysis(conn, analysis_id)
            return {"labels": analysis.labels(conn, home, analysis_id)}

    @app.get("/api/thread/{post_id}/media/{position}")
    def thread_media_file(post_id: str, position: int):
        post_id = post_id_of(post_id)
        with database() as conn:
            row = conn.execute("SELECT local_path, mime FROM thread_media WHERE post_id=? AND "
                               "position=? AND status='ok'", (post_id, position)).fetchone()
        cfg = load_config(home)
        if row is None or not row["local_path"]:
            raise UserError("That image was not downloaded.", f"{post_id} #{position}", 404)
        path = (cfg.home / row["local_path"]).resolve()
        if cfg.exports_dir.resolve() not in path.parents or not path.is_file():
            raise UserError("That image file is missing. Fetch the post again.",
                            row["local_path"], 404)
        return FileResponse(path, media_type=row["mime"] or None,
                            headers={"Cache-Control": "no-cache"})

    @app.get("/api/thread/{post_id}/comments")
    def thread_comments(post_id: str):
        post_id = post_id_of(post_id)
        with database() as conn:
            if conn.execute("SELECT 1 FROM posts WHERE id=?", (post_id,)).fetchone() is None:
                raise UserError("That post has not been downloaded yet.", post_id, 404)
            tree = fetch_thread.load_tree(conn, post_id)
        return {"post_id": post_id, "comments": [
            {"id": c["id"], "author": c["author"], "depth": c["depth"], "score": c["score"],
             "text": c["text"], "placeholder": c["placeholder"], "is_op": c["is_op"],
             "reply_count": c["reply_count"], "parent": c["parent"]} for c in tree]}

    # ---- exports ---------------------------------------------------------------------------

    def exports_dir(sub: str) -> Path:
        return load_config(home).exports_dir / sub

    @app.get("/api/projects/{subreddit}/exports")
    def exports_info(subreddit: str):
        sub = sub_of(subreddit)
        out = exports_dir(sub)
        formats = []
        for name in FORMATS:
            path = out / EXPORT_FILES[name]
            files = sorted(path.glob("*.md")) if path.is_dir() else ([path] if path.is_file()
                                                                     else [])
            formats.append({
                "format": name, "path": EXPORT_FILES[name], "exists": bool(files),
                "files": len(files), "bytes": sum(f.stat().st_size for f in files),
                "modified": max((int(f.stat().st_mtime) for f in files), default=None)})
        chunks = [{"name": f.name, "tokens": est_tokens(f.read_text(encoding="utf-8"))}
                  for f in sorted((out / "chunks").glob("chunk_*.md"))]
        with database() as conn:
            pack = query.get_pack(conn, sub)
            threads = conn.execute("SELECT COUNT(*) FROM threads WHERE subreddit=?",
                                   (sub,)).fetchone()[0]
            comments = conn.execute("SELECT COUNT(*) FROM comments WHERE subreddit=?",
                                    (sub,)).fetchone()[0]
            auto = compact_default(conn, sub)
        return {"dir": str(out), "exists": out.is_dir(), "formats": formats, "chunks": chunks,
                "prompts": prompt_lenses(sub), "pack_size": len(pack), "threads": threads,
                "chunk_token_limit": load_config(home).chunk_tokens, "comments": comments,
                "compact_default": auto, "compact_size": COMPACT_DEFAULT}

    @app.get("/api/projects/{subreddit}/export-preview")
    def export_preview(subreddit: str, min_score: float = 0, top: int = 100, compact: int = 0,
                       use_pack: bool = False):
        """Estimated tokens and number of chunks for these options, before anything is written."""
        sub = sub_of(subreddit)
        if top < 1 or compact < 0:
            raise UserError("Top threads must be 1 or more, and compact 0 or more.")
        with database() as conn:
            pack = query.get_pack(conn, sub) if use_pack else None
            return preview_export(conn, load_config(home), sub, min_score, top, compact, pack)

    @app.get("/api/projects/{subreddit}/chunks/{name}")
    def chunk_text(subreddit: str, name: str):
        path = exports_dir(sub_of(subreddit)) / "chunks" / Path(name).name
        if not (path.is_file() and path.name.startswith("chunk_") and path.suffix == ".md"):
            raise UserError("That chunk file does not exist any more. Export the chunks again.",
                            name, 404)
        text = path.read_text(encoding="utf-8")
        return {"name": path.name, "tokens": est_tokens(text), "text": text}

    @app.post("/api/projects/{subreddit}/open-exports")
    def open_exports(subreddit: str):
        out = exports_dir(sub_of(subreddit))
        out.mkdir(parents=True, exist_ok=True)
        open_folder(out)
        return {"opened": str(out)}

    # ---- signals ---------------------------------------------------------------------------

    def check_language(lang: str) -> str:
        if lang not in LANGUAGES:
            raise UserError("That language is not available. Choose English or Dutch.", lang)
        return lang

    def clean_lists(lists: dict[str, list[str]]) -> dict[str, list[str]]:
        cleaned = {}
        for category in CATEGORIES:
            seen, phrases = set(), []
            for phrase in lists.get(category) or []:
                phrase = " ".join(str(phrase).split())
                if phrase and phrase.lower() not in seen:
                    seen.add(phrase.lower())
                    phrases.append(phrase)
            cleaned[category] = phrases
        return cleaned

    @app.get("/api/signals")
    def signals_get(lang: str = ""):
        cfg = load_config(home)
        lang = check_language(lang or cfg.language)
        return {"lang": lang, "build_language": cfg.language, "languages": list(LANGUAGES),
                "categories": list(CATEGORIES), "lists": Signals.load(home, lang).lists,
                "file": str(signals_path(home, lang))}

    @app.put("/api/signals")
    def signals_put(body: SignalsBody, lang: str = ""):
        cfg = load_config(home)
        lang = check_language(lang or cfg.language)
        lists = clean_lists(body.lists)
        path = signals_path(home, lang)
        header = ("# Pain-signal phrases. One phrase per line, matched case-insensitively on "
                  "whole words.\n# Saved from the reddit-miner Signals screen.\n\n")
        path.write_text(header + yaml.safe_dump(lists, sort_keys=False, allow_unicode=True),
                        encoding="utf-8")
        return {"lang": lang, "lists": Signals.load(home, lang).lists}

    @app.post("/api/signals/test")
    def signals_test(body: SignalsTest):
        signals = Signals(clean_lists(body.lists))
        matches = signals.match(body.text)
        return {"matches": matches, "promo_suspect": "noise_filter" in matches,
                "total_hits": sum(n for c in matches.values() for n in c.values())}

    # ---- settings --------------------------------------------------------------------------

    def settings_view() -> dict:
        cfg = load_config(home)
        return {"rate_limit_per_sec": cfg.rate_limit_per_sec, "language": cfg.language,
                "languages": list(LANGUAGES), "data_folder": str(home), "salt": cfg.salt,
                "next_data_folder": str(home_dir()), "version": __version__}

    @app.get("/api/settings")
    def settings_get():
        return settings_view()

    @app.put("/api/settings")
    def settings_put(body: SettingsBody):
        changes: dict = {}
        if body.rate_limit_per_sec is not None:
            changes["rate_limit_per_sec"] = body.rate_limit_per_sec
        if body.language is not None:
            changes["language"] = check_language(body.language)
        if changes:
            update_config(home, **changes)
        restart = False
        if body.data_folder and Path(body.data_folder) != home:
            folder = Path(body.data_folder).expanduser()
            if not folder.is_absolute():
                raise UserError("Give the full path of the data folder, for example "
                                "D:\\reddit-data.", body.data_folder)
            try:
                set_data_folder(folder)
            except OSError as exc:
                raise UserError("That folder could not be created or used. Check the path and "
                                "that you may write there.", str(exc)) from None
            restart = True
        return {**settings_view(), "restart_required": restart}

    @app.post("/api/settings/regenerate-salt")
    def settings_new_salt():
        with database() as conn:
            if conn.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1"
                            ).fetchone():
                raise UserError("A job is running. Wait for it to finish or pause it before "
                                "changing the salt.", status=409)
        regenerate_salt(home)
        return settings_view()

    # ---- AI provider (thread mode) ---------------------------------------------------------
    # The API key is written to the operating system's credential store and is never sent
    # back, logged or stored anywhere else.

    def ai_provider_id(value: str) -> str:
        if value not in AI_PRESETS:
            raise UserError("Choose one of the listed AI providers.", value)
        return value

    @app.get("/api/ai/settings")
    def ai_settings_get():
        return ai_service.view(home)

    @app.put("/api/ai/settings")
    def ai_settings_put(body: AISettingsBody):
        try:
            return ai_service.update(home, **body.model_dump())
        except (ValueError, TypeError) as exc:
            raise UserError(str(exc) or "Some AI settings are not valid.") from None

    @app.put("/api/ai/key")
    def ai_key_put(body: AIKeyBody):
        try:
            ai_keys.set_key(ai_provider_id(body.provider), body.key)
        except ai_keys.KeyStoreError as exc:
            raise UserError(str(exc), exc.__cause__.__class__.__name__ if exc.__cause__
                            else None) from None
        return ai_service.view(home)

    @app.delete("/api/ai/key")
    def ai_key_delete(provider: str):
        try:
            ai_keys.delete_key(ai_provider_id(provider))
        except ai_keys.KeyStoreError as exc:
            raise UserError(str(exc)) from None
        return ai_service.view(home)

    @app.post("/api/ai/test")
    def ai_test(body: AITestBody):
        try:
            return ai_service.test_connection(home, body.slot)
        except LLMError as exc:
            raise UserError(exc.message, exc.details,
                            400 if exc.kind in ("config", "auth", "model", "credits")
                            else 502) from None
        except ai_keys.KeyStoreError as exc:
            raise UserError(str(exc)) from None

    @app.get("/api/ai/models")
    def ai_models(refresh: bool = False):
        """The OpenRouter model list (cached for a week in the data folder)."""
        base = ai_service.view(home)
        openrouter = next(p for p in base["providers"] if p["id"] == "openrouter")
        try:
            models, fetched = ai_pricing.load_catalog(home, openrouter["base_url"], refresh)
        except Exception as exc:   # noqa: BLE001 - any network or format problem
            cached = ai_pricing.cached_catalog(home)
            if cached:
                return {"models": [m.view() for m in cached.values()], "fetched_at": None,
                        "stale": True}
            raise UserError("The OpenRouter model list could not be downloaded. You can still "
                            "type a model id by hand.", f"{exc.__class__.__name__}: {exc}",
                            502) from None
        return {"models": [m.view() for m in models], "fetched_at": fetched, "stale": False}

    # ---- the built frontend ----------------------------------------------------------------

    if (WEB_DIR / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=WEB_DIR / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str):
        if path.startswith("api/"):
            raise UserError("That address does not exist.", path, 404)
        index = WEB_DIR / "index.html"
        candidate = WEB_DIR / Path(path).name if path else index
        if path and candidate.is_file() and candidate.parent == WEB_DIR:
            return FileResponse(candidate)
        if index.is_file():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return HTMLResponse("<h1>reddit-miner</h1><p>The interface has not been built yet. "
                            "Run <code>npm install</code> and <code>npm run build</code> in the "
                            "<code>frontend</code> folder.</p>", status_code=503)

    return app


def open_folder(path: Path) -> None:
    """Show a folder in the system file manager."""
    if sys.platform == "win32":
        os.startfile(path)   # noqa: S606 - a local folder we created
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def is_our_server(port: int) -> bool:
    import httpx
    try:
        reply = httpx.get(f"http://{HOST}:{port}/api/health", timeout=1.5)
        return reply.status_code == 200 and reply.json().get("app") == "reddit-miner"
    except (httpx.HTTPError, ValueError):
        return False


def port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        return sock.connect_ex((HOST, port)) != 0


def choose_port(preferred: int = DEFAULT_PORT) -> int:
    for port in range(preferred, preferred + 50):
        if port_is_free(port):
            return port
    raise RuntimeError("No free local port found for the reddit-miner UI.")


def serve(port: int | None = None, open_browser: bool = True) -> None:
    """Start the UI server on 127.0.0.1 and open it in the browser."""
    import threading
    import webbrowser

    import uvicorn

    preferred = port or DEFAULT_PORT
    if is_our_server(preferred):          # already running: just show it again
        print(f"reddit-miner is already running at http://{HOST}:{preferred}")
        if open_browser:
            webbrowser.open(f"http://{HOST}:{preferred}")
        return
    port = choose_port(preferred)
    url = f"http://{HOST}:{port}"
    home = home_dir()
    try:
        lock = DataFolderLock(home, url)
    except AlreadyRunning as exc:
        print(str(exc))
        raise SystemExit(1) from None
    try:
        print(f"reddit-miner UI: {url}  (data folder: {home})\nPress Ctrl+C to stop.", flush=True)
        if open_browser:
            threading.Timer(1.0, lambda: webbrowser.open(url)).start()
        uvicorn.run(create_app(home, lock=lock), host=HOST, port=port, log_level="warning")
    finally:
        lock.release()
