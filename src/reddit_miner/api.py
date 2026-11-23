"""Arctic Shift API client: polite rate limiting and retries with exponential backoff.

Endpoints and parameter names follow github.com/ArthurHeitmann/arctic_shift (api/README.md):
/api/posts/search, /api/comments/search (subreddit, link_id, after, before, sort, limit),
/api/posts/ids (ids; thread mode) and
/api/time_series (key=r/<sub>/posts/count, precision, after, before). `after` and `before`
are both exclusive.
"""

from __future__ import annotations

import time

import httpx

from . import __version__
from .config import Config

# Tests replace this with an httpx.MockTransport so the suite never touches the network.
TRANSPORT: httpx.BaseTransport | None = None

MAX_BACKOFF_SEC = 60.0


class ApiError(Exception):
    """The API could not be reached or kept failing after all retries."""


def _sleep(seconds: float) -> None:
    if seconds > 0:
        time.sleep(seconds)


class ArcticShiftClient:
    def __init__(self, cfg: Config):
        self.rate = cfg.rate_limit_per_sec
        self.max_retries = cfg.max_retries
        self.requests_made = 0
        self._last_request = 0.0
        self._http = httpx.Client(
            base_url=cfg.api_base_url,
            timeout=cfg.request_timeout_sec,
            headers={"User-Agent": f"reddit-miner/{__version__}"},
            transport=TRANSPORT,
        )

    def close(self) -> None:
        self._http.close()

    def _throttle(self) -> None:
        if self.rate > 0:
            wait = self._last_request + 1.0 / self.rate - time.monotonic()
            _sleep(wait)
        self._last_request = time.monotonic()

    def _get(self, path: str, params: dict) -> list:
        params = {k: v for k, v in params.items() if v is not None}
        last_error = "unknown error"
        for attempt in range(self.max_retries + 1):
            if attempt:
                _sleep(min(2.0 ** attempt, MAX_BACKOFF_SEC))
            self._throttle()
            self.requests_made += 1
            try:
                resp = self._http.get(path, params=params)
            except httpx.TransportError as exc:
                last_error = f"network error: {exc.__class__.__name__}: {exc}"
                continue
            if resp.status_code == 429:
                reset = resp.headers.get("X-RateLimit-Reset", "")
                _sleep(min(float(reset), 300.0) if reset.replace(".", "", 1).isdigit() else 0)
                last_error = "rate limited (HTTP 429)"
                continue
            try:
                payload = resp.json()
            except ValueError:
                payload = {}
            error = payload.get("error") if isinstance(payload, dict) else None
            # the server reports its own query timeouts as e.g. HTTP 422
            # {"error": "Timeout. Maybe slow down a bit"}; those succeed on a later attempt
            busy = error and any(s in str(error).lower()
                                 for s in ("timeout", "timed out", "slow down"))
            if resp.status_code >= 500 or resp.status_code == 408 or busy:
                last_error = f"HTTP {resp.status_code}: {error or resp.text[:200]}"
                continue
            if resp.status_code >= 400 or error:
                raise ApiError(f"API rejected the request (HTTP {resp.status_code}): "
                               f"{error or resp.text[:200]}")
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, list):
                last_error = "unexpected response shape (no 'data' list)"
                continue
            return data
        raise ApiError(f"Arctic Shift API failed after {self.max_retries + 1} attempts "
                       f"({last_error})")

    def search(self, kind: str, **params) -> list[dict]:
        """kind is 'posts' or 'comments'. Results come back sorted by created_utc ascending."""
        params.setdefault("sort", "asc")
        params.setdefault("limit", "auto")  # the largest page the server is willing to give
        return self._get(f"/api/{kind}/search", params)

    def post_by_id(self, post_id: str) -> dict | None:
        """One post by its id (thread mode), or None when the archive does not have it."""
        rows = self._get("/api/posts/ids", {"ids": post_id})
        return next((r for r in rows if r.get("id") == post_id), None)

    def count(self, subreddit: str, kind: str, since: int, until: int) -> int:
        """Approximate number of posts/comments in the window, from the daily time series."""
        day_start = since - since % 86400
        rows = self._get("/api/time_series", {
            "key": f"r/{subreddit}/{kind}/count", "precision": "day",
            "after": day_start, "before": until,
        })
        return sum(int(r.get("value") or 0) for r in rows if day_start <= int(r["date"]) < until)
