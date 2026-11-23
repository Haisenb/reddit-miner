"""Shared test setup. Nothing in this suite touches the network.

The Arctic Shift API is replaced by FakeArcticShift: an in-process server that answers from
responses recorded once from the real API (tests/fixtures/arctic_*.json, authors replaced by
pseudonyms) and applies the same after/before/sort/limit semantics as the real one.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import keyring
import keyring.backend
import keyring.errors
import pytest
import yaml

from reddit_miner import api, config, db, fetch, media
from reddit_miner.llm import openai_compat, pricing

FIXTURES = Path(__file__).parent / "fixtures"
SUB = "bookkeeping"
SINCE, UNTIL = 1791590400, 1791849600      # 2026-10-10 00:00 .. 2026-10-13 00:00 UTC
SINCE_ARG, UNTIL_ARG = "2026-10-10", "2026-10-12"
PAGE_SIZE = 7                               # small pages so pagination is really exercised


def load_fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeArcticShift:
    def __init__(self):
        self.posts = load_fixture("arctic_posts.json")
        self.comments = load_fixture("arctic_comments.json")
        self.series = load_fixture("arctic_time_series.json")
        self.requests: list[tuple[str, dict]] = []
        self.fail_after: int | None = None   # after N requests every call is a network error
        self.busy_times = 0                  # the next N calls answer HTTP 422 "Timeout"
        self.count_override: dict[str, int] = {}
        self.gate = None                     # a threading.Event: calls wait on it ...
        self.gate_after = 0                  # ... once this many requests have been served

    def handler(self, request: httpx.Request) -> httpx.Response:
        params = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        path = request.url.path
        if self.fail_after is not None and len(self.requests) >= self.fail_after:
            raise httpx.ConnectError("simulated outage", request=request)
        if self.gate is not None and len(self.requests) >= self.gate_after:
            self.gate.wait(15)
        self.requests.append((path, params))
        if self.busy_times > 0:
            self.busy_times -= 1
            return httpx.Response(422, json={"data": None,
                                             "error": "Timeout. Maybe slow down a bit"})
        if path == "/api/time_series":
            kind = params["key"].split("/")[2]
            if kind in self.count_override:
                return httpx.Response(200, json={"data": [
                    {"date": int(params["after"]), "value": self.count_override[kind]}]})
            return httpx.Response(200, json={"data": self.series[kind]})
        if path == "/api/posts/ids":
            wanted = set(params["ids"].split(","))
            return httpx.Response(200, json={"data": [r for r in self.posts if r["id"] in wanted]})
        if int(params.get("after", 1)) <= 0:    # the real API answers exactly this for after=0
            return httpx.Response(400, json={
                "data": None, "error": "'after' must be a valid date (epoch, ISO, or relative)"})
        kind = path.split("/")[2]
        rows = self.posts if kind == "posts" else self.comments
        if "subreddit" in params:
            rows = [r for r in rows if r["subreddit"].lower() == params["subreddit"].lower()]
        if "link_id" in params:
            rows = [r for r in rows if r["link_id"] == "t3_" + params["link_id"].removeprefix("t3_")]
        if "after" in params:
            rows = [r for r in rows if r["created_utc"] > int(params["after"])]
        if "before" in params:
            rows = [r for r in rows if r["created_utc"] < int(params["before"])]
        assert params.get("sort") == "asc" and params.get("limit") == "auto"
        rows = sorted(rows, key=lambda r: (r["created_utc"], r["id"]))[:PAGE_SIZE]
        return httpx.Response(200, json={"data": rows})

    def paths(self, start: int = 0) -> list[str]:
        return [p for p, _ in self.requests[start:]]


class MemoryKeyring(keyring.backend.KeyringBackend):
    """Stands in for Windows Credential Manager in every test."""

    priority = 1

    def __init__(self):
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        if (service, username) not in self.store:
            raise keyring.errors.PasswordDeleteError("not found")
        del self.store[(service, username)]


@pytest.fixture(autouse=True)
def offline_ai(monkeypatch):
    """Every test: an in-memory keyring, and AI hosts that fail loudly unless a test installs
    its own fake. Nothing can reach the real credential store or an AI provider."""
    memory = MemoryKeyring()
    previous = keyring.get_keyring()
    keyring.set_keyring(memory)

    def no_ai_hosts(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"a test tried to reach {request.url}")

    monkeypatch.setattr(openai_compat, "TRANSPORT", httpx.MockTransport(no_ai_hosts))
    monkeypatch.setattr(openai_compat, "_sleep", lambda seconds: None)
    monkeypatch.setattr(pricing, "TRANSPORT", httpx.MockTransport(no_ai_hosts))
    yield memory
    keyring.set_keyring(previous)


@pytest.fixture
def home(tmp_path, monkeypatch):
    """An isolated data folder with unthrottled API settings."""
    monkeypatch.setenv("REDDIT_MINER_HOME", str(tmp_path))
    (tmp_path / "config.yaml").write_text(yaml.safe_dump({
        "salt": "test-salt", "rate_limit_per_sec": 0, "max_retries": 2}), encoding="utf-8")
    return tmp_path


@pytest.fixture
def server(monkeypatch):
    fake = FakeArcticShift()
    monkeypatch.setattr(api, "TRANSPORT", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(api, "_sleep", lambda seconds: None)       # no real waiting in tests
    monkeypatch.setattr(fetch, "ASSUMED_PAGE_SIZE", PAGE_SIZE)

    def no_image_hosts(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"a test tried to download {request.url}")

    monkeypatch.setattr(media, "TRANSPORT", httpx.MockTransport(no_image_hosts))
    monkeypatch.setattr(media, "_sleep", lambda seconds: None)
    return fake


@pytest.fixture
def cfg(home):
    return config.load_config(home)


@pytest.fixture
def conn(cfg):
    connection = db.connect(cfg.db_path)
    yield connection
    connection.close()


def make_post(pid: str, **over) -> dict:
    raw = {"id": pid, "subreddit": "TestSub", "title": f"Title {pid}", "selftext": "Body text",
           "author": "op_user", "created_utc": 1_700_000_000, "score": 10, "num_comments": 0,
           "link_flair_text": None, "permalink": f"/r/TestSub/comments/{pid}/title/",
           "url": f"https://www.reddit.com/r/TestSub/comments/{pid}/title/", "is_self": True,
           "removed_by_category": None}
    raw.update(over)
    return raw


def make_comment(cid: str, link: str, parent: str | None = None, **over) -> dict:
    raw = {"id": cid, "subreddit": "TestSub", "link_id": f"t3_{link}",
           "parent_id": f"t1_{parent}" if parent else f"t3_{link}", "body": f"comment {cid}",
           "author": f"user_{cid}", "created_utc": 1_700_000_100, "score": 1,
           "permalink": f"/r/TestSub/comments/{link}/title/{cid}/"}
    raw.update(over)
    return raw


@pytest.fixture
def seed(conn, cfg):
    """Insert hand-written posts/comments (already marked as having their comments fetched)."""
    def _seed(posts: list[dict], comments: list[dict]) -> None:
        db.upsert_posts(conn, posts, cfg, comments_fetched_at=1)
        db.upsert_comments(conn, comments, cfg)
        conn.commit()
    return _seed
