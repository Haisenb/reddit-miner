"""Offline ingestion of Arctic Shift / Watchful1 .zst NDJSON dumps (streaming)."""

from __future__ import annotations

import io
import json
import sqlite3
from pathlib import Path
from typing import Callable, Iterator

import zstandard

from .config import Config
from .db import now_ts, upsert_comments, upsert_posts

BATCH = 2000


def iter_lines(path: Path) -> Iterator[str]:
    """Yield decompressed lines one at a time; the dump is never held in memory."""
    with open(path, "rb") as fh:
        # monthly dumps are compressed with a 2 GB window
        reader = zstandard.ZstdDecompressor(max_window_size=2**31).stream_reader(fh)
        yield from io.TextIOWrapper(reader, encoding="utf-8", errors="replace")


def ingest_dump(conn: sqlite3.Connection, cfg: Config, path: Path, sub: str,
                echo: Callable[[str], None]) -> dict:
    files = [path] if path.is_file() else sorted(path.rglob("*.zst"))
    if not files:
        raise FileNotFoundError(f"No .zst files found at {path}")
    totals = {"posts": 0, "comments": 0, "lines": 0}
    for file in files:
        posts: list[dict] = []
        comments: list[dict] = []
        before = (totals["posts"], totals["comments"])

        def flush() -> None:
            totals["posts"] += upsert_posts(conn, posts, cfg, comments_fetched_at=now_ts())
            totals["comments"] += upsert_comments(conn, comments, cfg)
            conn.commit()
            posts.clear()
            comments.clear()

        for line in iter_lines(file):
            totals["lines"] += 1
            if sub not in line.lower():   # cheap pre-filter before parsing JSON
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if str(obj.get("subreddit") or "").lower() != sub:
                continue
            if "title" in obj:
                posts.append(obj)
            elif "body" in obj and obj.get("link_id"):
                comments.append(obj)
            if len(posts) + len(comments) >= BATCH:
                flush()
        flush()
        echo(f"  {file.name}: {totals['posts'] - before[0]:,} posts, "
             f"{totals['comments'] - before[1]:,} comments for r/{sub}")
    return totals
