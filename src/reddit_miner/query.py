"""Read-only queries used by the web UI: projects, thread lists, search, research pack."""

from __future__ import annotations

import json
import re
import sqlite3

SORT_COLUMNS = {"score": "score", "created": "created_utc", "comments": "num_comments",
                "upvotes": "post_score", "title": "title COLLATE NOCASE"}


def list_projects(conn: sqlite3.Connection) -> list[dict]:
    """Every subreddit that has data or a fetch on record."""
    projects: dict[str, dict] = {}

    def entry(sub: str) -> dict:
        return projects.setdefault(sub, {
            "subreddit": sub, "posts": 0, "comments": 0, "threads": 0, "removed_posts": 0,
            "first_post_utc": None, "last_post_utc": None, "fetch": None})

    for r in conn.execute("SELECT subreddit, COUNT(*) AS n, MIN(created_utc) AS first, "
                          "MAX(created_utc) AS last, COALESCE(SUM(body_deleted), 0) AS removed "
                          "FROM posts GROUP BY subreddit"):
        entry(r["subreddit"]).update(posts=r["n"], first_post_utc=r["first"],
                                     last_post_utc=r["last"], removed_posts=r["removed"])
    for r in conn.execute("SELECT subreddit, COUNT(*) AS n FROM comments GROUP BY subreddit"):
        entry(r["subreddit"])["comments"] = r["n"]
    for r in conn.execute("SELECT subreddit, COUNT(*) AS n FROM threads GROUP BY subreddit"):
        entry(r["subreddit"])["threads"] = r["n"]
    for r in conn.execute("SELECT * FROM fetch_state"):
        entry(r["subreddit"])["fetch"] = {
            "since_utc": r["since_utc"], "until_utc": r["until_utc"], "phase": r["phase"],
            "comments_mode": r["comments_mode"], "max_posts": r["max_posts"],
            "min_post_score": r["min_post_score"], "pages_fetched": r["pages_fetched"],
            "updated_at": r["updated_at"]}
    # a subreddit whose only data is posts downloaded in thread mode is not a project
    for r in conn.execute("SELECT p.subreddit, COUNT(*) AS n FROM posts p JOIN thread_posts t "
                          "ON t.post_id = p.id WHERE p.comments_fetched_at IS NULL "
                          "GROUP BY p.subreddit"):
        item = projects.get(r["subreddit"])
        if item and item["fetch"] is None and item["threads"] == 0 and item["posts"] == r["n"]:
            del projects[r["subreddit"]]
    return sorted(projects.values(), key=lambda p: p["subreddit"])


def fts_query(text: str) -> str | None:
    """Turn free text into a safe FTS5 query: all words must match, the last one as a prefix."""
    words = re.findall(r"\w+", text or "")
    if not words:
        return None
    return " ".join(f'"{w}"' for w in words[:-1]) + (" " if len(words) > 1 else "") \
        + f'"{words[-1]}"*'


def list_threads(conn: sqlite3.Connection, sub: str, *, q: str = "", signal: str = "",
                 min_score: float | None = None, flair: str = "", date_from: int | None = None,
                 date_to: int | None = None, pack_only: bool = False, sort: str = "score",
                 order: str = "desc", limit: int = 50, offset: int = 0) -> dict:
    where, params = ["t.subreddit = ?"], [sub]
    match = fts_query(q)
    if match:
        where.append("t.id IN (SELECT thread_id FROM threads_fts WHERE threads_fts MATCH ? "
                     "AND subreddit = ?)")
        params += [match, sub]
    if signal == "promo_suspect":
        where.append("t.promo_suspect = 1")
    elif signal:
        where.append("t.matched_signals LIKE ?")
        params.append(f'%"{signal}":%')
    if min_score is not None:
        where.append("t.score >= ?")
        params.append(min_score)
    if flair == "(none)":
        where.append("t.flair IS NULL")
    elif flair:
        where.append("t.flair = ?")
        params.append(flair)
    if date_from is not None:
        where.append("t.created_utc >= ?")
        params.append(date_from)
    if date_to is not None:
        where.append("t.created_utc < ?")
        params.append(date_to)
    if pack_only:
        where.append("p.thread_id IS NOT NULL")
    clause = " AND ".join(where)
    base = ("FROM threads t LEFT JOIN pack_items p ON p.subreddit = t.subreddit "
            f"AND p.thread_id = t.id WHERE {clause}")
    column = SORT_COLUMNS.get(sort, "score")
    direction = "ASC" if order == "asc" else "DESC"
    total = conn.execute(f"SELECT COUNT(*) {base}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT t.id, t.url, t.title, t.flair, t.created_utc, t.post_score, t.num_comments, "
        f"t.score, t.matched_signals, t.promo_suspect, t.op_reply_count, "
        f"p.thread_id IS NOT NULL AS in_pack {base} "
        f"ORDER BY t.{column} {direction}, t.id LIMIT ? OFFSET ?",
        [*params, max(1, min(limit, 500)), max(0, offset)]).fetchall()
    items = [{
        "id": r["id"], "url": r["url"], "title": r["title"], "flair": r["flair"],
        "created_utc": r["created_utc"], "upvotes": r["post_score"],
        "num_comments": r["num_comments"], "score": r["score"],
        "signals": [c for c in json.loads(r["matched_signals"] or "{}") if c != "noise_filter"],
        "promo_suspect": bool(r["promo_suspect"]), "op_reply_count": r["op_reply_count"],
        "in_pack": bool(r["in_pack"]),
    } for r in rows]
    return {"total": total, "items": items}


def list_flairs(conn: sqlite3.Connection, sub: str) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT flair FROM threads WHERE subreddit=? AND flair IS NOT NULL "
        "ORDER BY flair COLLATE NOCASE", (sub,))]


def get_thread(conn: sqlite3.Connection, thread_id: str) -> dict | None:
    r = conn.execute("SELECT * FROM threads WHERE id=?", (thread_id,)).fetchone()
    if r is None:
        return None
    in_pack = conn.execute("SELECT 1 FROM pack_items WHERE subreddit=? AND thread_id=?",
                           (r["subreddit"], thread_id)).fetchone() is not None
    return {
        "id": r["id"], "subreddit": r["subreddit"], "url": r["url"], "title": r["title"],
        "body": r["body"], "flair": r["flair"], "created_utc": r["created_utc"],
        "upvotes": r["post_score"], "num_comments": r["num_comments"], "score": r["score"],
        "score_breakdown": json.loads(r["score_breakdown"] or "{}"),
        "matched_signals": json.loads(r["matched_signals"] or "{}"),
        "promo_suspect": bool(r["promo_suspect"]), "op_reply_count": r["op_reply_count"],
        "domains": json.loads(r["domains"] or "{}"),
        "money_mentions": json.loads(r["money_mentions"] or "[]"),
        "brand_candidates": json.loads(r["brand_candidates"] or "[]"),
        "comments": json.loads(r["comments"] or "[]"),
        "removed_by": r["removed_by"], "in_pack": in_pack,
    }


def get_pack(conn: sqlite3.Connection, sub: str) -> list[str]:
    """Ids of the threads picked for the research pack that still exist, best score first."""
    return [r[0] for r in conn.execute(
        "SELECT p.thread_id FROM pack_items p JOIN threads t ON t.id = p.thread_id "
        "WHERE p.subreddit=? ORDER BY t.score DESC, t.id", (sub,))]


def set_pack(conn: sqlite3.Connection, sub: str, add: list[str], remove: list[str]) -> list[str]:
    conn.executemany("INSERT OR IGNORE INTO pack_items (subreddit, thread_id) VALUES (?, ?)",
                     [(sub, i) for i in add])
    conn.executemany("DELETE FROM pack_items WHERE subreddit=? AND thread_id=?",
                     [(sub, i) for i in remove])
    conn.commit()
    return get_pack(conn, sub)
