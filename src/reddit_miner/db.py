"""SQLite storage: schema, normalisation of raw API/dump records, upserts."""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path

from .config import Config, hash_author

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id TEXT PRIMARY KEY,
    subreddit TEXT NOT NULL,
    title TEXT,
    body TEXT,                       -- NULL when deleted/removed or empty
    body_deleted INTEGER NOT NULL DEFAULT 0,
    author_hash TEXT,
    is_bot INTEGER NOT NULL DEFAULT 0,
    created_utc INTEGER NOT NULL,
    score INTEGER NOT NULL DEFAULT 0,
    num_comments INTEGER NOT NULL DEFAULT 0,
    flair TEXT,
    permalink TEXT,
    url TEXT,
    comments_fetched_at INTEGER,     -- NULL until this post's comments were downloaded
    removed_by TEXT                  -- the archive's removed_by_category, if any
);
CREATE INDEX IF NOT EXISTS idx_posts_sub_created ON posts(subreddit, created_utc);

CREATE TABLE IF NOT EXISTS comments (
    id TEXT PRIMARY KEY,
    subreddit TEXT NOT NULL,
    link_id TEXT NOT NULL,           -- original form, e.g. t3_abc123
    parent_id TEXT NOT NULL,         -- original form, t1_... or t3_...
    body TEXT,                       -- NULL when deleted/removed
    is_deleted INTEGER NOT NULL DEFAULT 0,
    author_hash TEXT,
    is_bot INTEGER NOT NULL DEFAULT 0,
    created_utc INTEGER NOT NULL,
    score INTEGER NOT NULL DEFAULT 0,
    permalink TEXT
);
CREATE INDEX IF NOT EXISTS idx_comments_link ON comments(link_id);
CREATE INDEX IF NOT EXISTS idx_comments_sub_created ON comments(subreddit, created_utc);

CREATE TABLE IF NOT EXISTS fetch_state (
    subreddit TEXT PRIMARY KEY,
    since_utc INTEGER NOT NULL,
    until_utc INTEGER NOT NULL,
    args TEXT NOT NULL,              -- the command arguments, to recognise a resume
    comments_mode TEXT NOT NULL,
    min_post_score INTEGER,
    max_posts INTEGER NOT NULL,
    phase TEXT NOT NULL,             -- posts | comments | done
    posts_cursor INTEGER,
    comments_cursor INTEGER,
    current_post_id TEXT,
    pages_fetched INTEGER NOT NULL DEFAULT 0,
    started_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS threads (
    id TEXT PRIMARY KEY,
    subreddit TEXT NOT NULL,
    url TEXT,
    title TEXT,
    body TEXT,
    flair TEXT,
    created_utc INTEGER NOT NULL,
    post_score INTEGER NOT NULL DEFAULT 0,
    num_comments INTEGER NOT NULL DEFAULT 0,
    score REAL NOT NULL DEFAULT 0,
    score_breakdown TEXT,
    matched_signals TEXT,
    promo_suspect INTEGER NOT NULL DEFAULT 0,
    op_reply_count INTEGER NOT NULL DEFAULT 0,
    domains TEXT,
    money_mentions TEXT,
    brand_candidates TEXT,
    comments TEXT,
    built_at INTEGER,
    removed_by TEXT                  -- set when a moderator-removed post's text was kept
);
CREATE INDEX IF NOT EXISTS idx_threads_sub_score ON threads(subreddit, score);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,              -- fetch | build | export
    subreddit TEXT NOT NULL,
    params TEXT NOT NULL,            -- JSON
    status TEXT NOT NULL,            -- queued | running | paused | done | failed | cancelled
    control TEXT,                    -- pause | cancel, requested while running
    progress TEXT,                   -- JSON
    error_message TEXT,
    error_details TEXT,
    created_at INTEGER NOT NULL,
    started_at INTEGER,
    finished_at INTEGER,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS job_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    ts INTEGER NOT NULL,
    line TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_job_log_job ON job_log(job_id, id);

CREATE TABLE IF NOT EXISTS pack_items (   -- threads the user ticked for the research pack
    subreddit TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    PRIMARY KEY (subreddit, thread_id)
);

CREATE TABLE IF NOT EXISTS thread_posts (   -- thread mode: posts downloaded one at a time
    post_id TEXT PRIMARY KEY,
    subreddit TEXT NOT NULL,
    source_url TEXT,                 -- the address the user pasted
    phase TEXT NOT NULL,             -- comments | done
    comments_cursor INTEGER,         -- resume point while phase = comments
    comments_fetched INTEGER NOT NULL DEFAULT 0,
    max_comments INTEGER NOT NULL,   -- 0 = no cap
    capped INTEGER NOT NULL DEFAULT 0,
    archive_retrieved_utc INTEGER,   -- when the archive saved the post (scores are snapshots)
    started_at INTEGER NOT NULL,
    fetched_at INTEGER,              -- when the last complete download finished
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS thread_media (   -- thread mode: the post's images
    post_id TEXT NOT NULL,
    position INTEGER NOT NULL,       -- 1-based display order (gallery order)
    kind TEXT NOT NULL,              -- image | gallery | video_thumbnail | preview
    url TEXT NOT NULL,               -- the largest size (the original when known)
    fallback_url TEXT,               -- the archive's preview of the same image
    downloaded_from TEXT,
    local_path TEXT,                 -- relative to the data folder
    width INTEGER,
    height INTEGER,
    caption TEXT,
    mime TEXT,
    bytes INTEGER,
    status TEXT NOT NULL,            -- ok | gone | too_large | not_image | failed | skipped
    error TEXT,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (post_id, position)
);

CREATE TABLE IF NOT EXISTS analyses (       -- thread mode: one AI analysis of one post
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id TEXT NOT NULL,
    created INTEGER NOT NULL,
    goal TEXT,                       -- json: option_id, text, user_situation
    models TEXT NOT NULL,            -- json: scan, label, synthesize, vision, provider
    status TEXT NOT NULL,            -- scanning | awaiting_input | labelling | paused_budget |
                                     -- labelled | synthesizing | done | failed | cancelled
    budget REAL NOT NULL,            -- USD cap for this analysis
    cost TEXT NOT NULL,              -- json: totals and per step
    scan TEXT,                       -- json: the verified scan result
    entities TEXT,                   -- json: scan entities plus those merged while labelling
    settings TEXT,                   -- json: skip_low_value, parallel_batches
    coverage TEXT,                   -- json: labelled, skipped, dropped, nulled ...
    warnings TEXT,                   -- json list of plain-language warnings
    updated INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_analyses_post ON analyses(post_id, id);

CREATE TABLE IF NOT EXISTS analysis_labels (  -- label cache: independent of the user's goal
    comment_id TEXT NOT NULL,        -- the Reddit comment id
    schema_version INTEGER NOT NULL,
    model TEXT NOT NULL,
    label TEXT NOT NULL,             -- json, entity names instead of per-analysis ids
    created INTEGER NOT NULL,
    UNIQUE (comment_id, schema_version, model)
);

CREATE TABLE IF NOT EXISTS analysis_reports (
    analysis_id INTEGER NOT NULL,
    report TEXT NOT NULL,            -- json
    created INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS analysis_media (   -- vision cache: one description per image
    post_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    image_sha256 TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    model TEXT NOT NULL,
    description TEXT NOT NULL,       -- json
    created INTEGER NOT NULL,
    UNIQUE (image_sha256, schema_version, model)
);

CREATE VIRTUAL TABLE IF NOT EXISTS threads_fts USING fts5(
    thread_id UNINDEXED, subreddit UNINDEXED, title, body, comments
);
"""

_DELETED_RE = re.compile(r"^\[\s*(deleted|removed)(\s+by\s+[^\]]*)?\s*\]$", re.IGNORECASE)


def connect(path: Path, check_same_thread: bool = True) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    for table in ("posts", "threads"):   # databases created before this column existed
        if "removed_by" not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN removed_by TEXT")
    return conn


def is_deleted_text(text: str | None) -> bool:
    """True for '[deleted]', '[removed]', '[ Removed by Reddit ]' and similar markers."""
    return bool(text) and bool(_DELETED_RE.match(text.strip()))


def strip_prefix(thing_id: str) -> str:
    return thing_id[3:] if thing_id[:3] in ("t1_", "t3_") else thing_id


def _int(value, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


# removals made by a subreddit's own moderators or their automod rules
MOD_REMOVAL_CATEGORIES = ("moderator", "automod_filtered")


def normalise_post(raw: dict, cfg: Config, keep_mod_removed: bool = False) -> dict | None:
    """Turn a raw API/dump post into a storable row. Author names never leave this function.

    With keep_mod_removed, the text of a post removed by moderators is stored when the archive
    still has it (body_deleted stays 1); build only uses it if comments survive.
    """
    pid = raw.get("id")
    created = _int(raw.get("created_utc"), -1)
    if not pid or created < 0:
        return None
    author = raw.get("author")
    title = raw.get("title") or ""
    selftext = raw.get("selftext") or ""
    removed_by = raw.get("removed_by_category") or None
    text_gone = is_deleted_text(selftext) or not selftext.strip()
    body_deleted = is_deleted_text(selftext) or bool(removed_by)
    if is_deleted_text(title):
        title, body_deleted, text_gone = "[deleted]", True, True
    keep_text = not body_deleted or (keep_mod_removed and removed_by in MOD_REMOVAL_CATEGORIES)
    sub = str(raw.get("subreddit") or "").lower()
    permalink = raw.get("permalink") or f"/r/{sub}/comments/{pid}/"
    url = raw.get("url") or None
    if url and (raw.get("is_self") or "/comments/" + pid in url):
        url = None  # self posts link to themselves; only keep outbound links
    return {
        "id": pid,
        "subreddit": sub,
        "title": title,
        "body": selftext if keep_text and not text_gone else None,
        "body_deleted": int(body_deleted),
        "author_hash": hash_author(author, cfg.salt),
        "is_bot": int(bool(author) and author.lower() in cfg.bot_set),
        "created_utc": created,
        "score": _int(raw.get("score")),
        "num_comments": _int(raw.get("num_comments")),
        "flair": raw.get("link_flair_text") or None,
        "permalink": permalink,
        "url": url,
        "removed_by": removed_by,
    }


def normalise_comment(raw: dict, cfg: Config) -> dict | None:
    cid = raw.get("id")
    link_id = raw.get("link_id")
    created = _int(raw.get("created_utc"), -1)
    if not cid or not link_id or created < 0:
        return None
    author = raw.get("author")
    body = raw.get("body") or ""
    deleted = is_deleted_text(body)
    sub = str(raw.get("subreddit") or "").lower()
    link_id = link_id if link_id.startswith("t3_") else "t3_" + link_id
    permalink = raw.get("permalink") or f"/r/{sub}/comments/{strip_prefix(link_id)}/_/{cid}/"
    return {
        "id": cid,
        "subreddit": sub,
        "link_id": link_id,
        "parent_id": raw.get("parent_id") or link_id,
        "body": None if deleted else body,
        "is_deleted": int(deleted),
        "author_hash": hash_author(author, cfg.salt),
        "is_bot": int(bool(author) and author.lower() in cfg.bot_set),
        "created_utc": created,
        "score": _int(raw.get("score")),
        "permalink": permalink,
    }


_POST_UPSERT = """
INSERT INTO posts (id, subreddit, title, body, body_deleted, author_hash, is_bot, created_utc,
                   score, num_comments, flair, permalink, url, comments_fetched_at, removed_by)
VALUES (:id, :subreddit, :title, :body, :body_deleted, :author_hash, :is_bot, :created_utc,
        :score, :num_comments, :flair, :permalink, :url, :comments_fetched_at, :removed_by)
ON CONFLICT(id) DO UPDATE SET
    subreddit=excluded.subreddit, title=excluded.title, body=excluded.body,
    body_deleted=excluded.body_deleted, author_hash=excluded.author_hash, is_bot=excluded.is_bot,
    created_utc=excluded.created_utc, score=excluded.score, num_comments=excluded.num_comments,
    flair=excluded.flair, permalink=excluded.permalink, url=excluded.url,
    removed_by=excluded.removed_by,
    comments_fetched_at=COALESCE(excluded.comments_fetched_at, posts.comments_fetched_at)
"""

_COMMENT_UPSERT = """
INSERT INTO comments (id, subreddit, link_id, parent_id, body, is_deleted, author_hash, is_bot,
                      created_utc, score, permalink)
VALUES (:id, :subreddit, :link_id, :parent_id, :body, :is_deleted, :author_hash, :is_bot,
        :created_utc, :score, :permalink)
ON CONFLICT(id) DO UPDATE SET
    subreddit=excluded.subreddit, link_id=excluded.link_id, parent_id=excluded.parent_id,
    body=excluded.body, is_deleted=excluded.is_deleted, author_hash=excluded.author_hash,
    is_bot=excluded.is_bot, created_utc=excluded.created_utc, score=excluded.score,
    permalink=excluded.permalink
"""


def upsert_posts(conn: sqlite3.Connection, raws: list[dict], cfg: Config,
                 comments_fetched_at: int | None = None, keep_mod_removed: bool = False) -> int:
    rows = []
    for raw in raws:
        row = normalise_post(raw, cfg, keep_mod_removed)
        if row:
            row["comments_fetched_at"] = comments_fetched_at
            rows.append(row)
    conn.executemany(_POST_UPSERT, rows)
    return len(rows)


def upsert_comments(conn: sqlite3.Connection, raws: list[dict], cfg: Config) -> int:
    rows = [row for row in (normalise_comment(raw, cfg) for raw in raws) if row]
    conn.executemany(_COMMENT_UPSERT, rows)
    return len(rows)


def now_ts() -> int:
    return int(time.time())
