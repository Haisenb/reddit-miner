"""build: clean, rebuild comment trees, score and store assembled threads."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Callable

from .clean import assemble_tree, normalise_ws, scrub_mentions
from .config import Config
from .db import now_ts
from .extract import extract_brand_candidates, extract_domains, extract_money
from .signals import Signals, score_thread

BRAND_MIN_THREADS = 3
DELETED_BODY = "[deleted]"


def _digest(*parts: str | None) -> bytes:
    return hashlib.md5("\x1f".join(p or "" for p in parts).encode("utf-8")).digest()


def find_duplicate_comments(conn: sqlite3.Connection, sub: str) -> set[str]:
    """Exact duplicates: the same author posting identical text again (earliest copy is kept).

    Comments without a known author are only compared within their own thread.
    """
    seen: set[bytes] = set()
    duplicates: set[str] = set()
    rows = conn.execute(
        "SELECT id, link_id, author_hash, body FROM comments WHERE subreddit=? AND is_deleted=0 "
        "AND is_bot=0 AND body IS NOT NULL ORDER BY created_utc, id", (sub,))
    for row in rows:
        text = normalise_ws(row["body"])
        if not text:
            continue
        key = _digest(row["author_hash"] or row["link_id"], text)
        if key in seen:
            duplicates.add(row["id"])
        else:
            seen.add(key)
    return duplicates


def find_duplicate_posts(conn: sqlite3.Connection, sub: str) -> set[str]:
    """Posts with the same author, title and body: keep the one with the most comments."""
    seen: set[bytes] = set()
    duplicates: set[str] = set()
    rows = conn.execute(
        "SELECT id, author_hash, title, body FROM posts WHERE subreddit=? AND is_bot=0 "
        "AND comments_fetched_at IS NOT NULL ORDER BY num_comments DESC, created_utc, id", (sub,))
    for row in rows:
        key = _digest(row["author_hash"], normalise_ws(row["title"]), normalise_ws(row["body"]))
        if key in seen:
            duplicates.add(row["id"])
        else:
            seen.add(key)
    return duplicates


def build(conn: sqlite3.Connection, cfg: Config, sub: str, lang: str,
          echo: Callable[[str], None]) -> dict:
    signals = Signals.load(cfg.home, lang)
    dup_comments = find_duplicate_comments(conn, sub)
    dup_posts = find_duplicate_posts(conn, sub)

    conn.execute("DELETE FROM threads WHERE subreddit=?", (sub,))
    conn.execute("DELETE FROM threads_fts WHERE subreddit=?", (sub,))

    posts = conn.execute(
        "SELECT * FROM posts WHERE subreddit=? AND is_bot=0 AND comments_fetched_at IS NOT NULL "
        "ORDER BY created_utc, id", (sub,)).fetchall()
    stats = {"posts_considered": len(posts), "threads": 0, "duplicate_posts": 0,
             "duplicate_comments": len(dup_comments), "empty_dropped": 0, "promo_suspect": 0}
    brand_threads: dict[str, int] = {}
    built_at = now_ts()

    for post in posts:
        if post["id"] in dup_posts:
            stats["duplicate_posts"] += 1
            continue
        rows = [dict(r) for r in conn.execute(
            "SELECT id, parent_id, body, is_deleted, is_bot, author_hash, score, created_utc "
            "FROM comments WHERE link_id=?", ("t3_" + post["id"],))]
        tree = assemble_tree(rows, dup_comments)
        kept = [c for c in tree if not c["placeholder"]]
        title = scrub_mentions(normalise_ws(post["title"]))
        # body_deleted with text still stored = a moderator-removed post kept on request
        # (fetch --keep-mod-removed); its text is only used when comments survive
        kept_removed = bool(post["body_deleted"] and post["body"] and kept)
        body = scrub_mentions(normalise_ws(post["body"])) \
            if not post["body_deleted"] or kept_removed else ""
        # a post whose own text is gone and that has no surviving replies carries no evidence
        if (post["body_deleted"] or title == DELETED_BODY) and not kept:
            stats["empty_dropped"] += 1
            continue

        op = post["author_hash"]
        op_reply_count = sum(1 for c in kept if op and c["author"] == op)
        post_text = f"{title}\n{body}" if title != DELETED_BODY else body
        comment_texts = [c["text"] for c in kept]
        post_hits = signals.match(post_text)
        comment_hits: dict[str, dict[str, int]] = {}
        for text in comment_texts:
            for category, phrases in signals.match(text).items():
                bucket = comment_hits.setdefault(category, {})
                for phrase, n in phrases.items():
                    bucket[phrase] = bucket.get(phrase, 0) + n
        score, breakdown, matched, promo = score_thread(
            post_hits, comment_hits, post["score"], len(kept), op_reply_count)

        all_texts = [post_text, *comment_texts]
        domains = extract_domains([post["url"] or "", *all_texts])
        money = extract_money(all_texts)
        brands = sorted(extract_brand_candidates(all_texts))
        for brand in brands:
            brand_threads[brand] = brand_threads.get(brand, 0) + 1

        comments_out = [{"id": c["id"], "author": c["author"], "depth": c["depth"],
                         "score": c["score"], "text": c["text"]} for c in tree]
        conn.execute(
            "INSERT INTO threads (id, subreddit, url, title, body, flair, created_utc, post_score, "
            "num_comments, score, score_breakdown, matched_signals, promo_suspect, "
            "op_reply_count, domains, money_mentions, brand_candidates, comments, built_at, "
            "removed_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (post["id"], sub, "https://www.reddit.com" + (post["permalink"] or ""), title,
             DELETED_BODY if post["body_deleted"] and not kept_removed else body,
             post["flair"], post["created_utc"],
             post["score"], len(kept), score, json.dumps(breakdown), json.dumps(matched),
             int(promo), op_reply_count, json.dumps(domains), json.dumps(money),
             json.dumps(brands), json.dumps(comments_out, ensure_ascii=False), built_at,
             post["removed_by"] if kept_removed else None))
        conn.execute(
            "INSERT INTO threads_fts (thread_id, subreddit, title, body, comments) "
            "VALUES (?,?,?,?,?)",
            (post["id"], sub, "" if title == DELETED_BODY else title, body,
             "\n".join(comment_texts)))
        stats["threads"] += 1
        stats["promo_suspect"] += int(promo)

    # second pass: a brand candidate must appear in at least 3 different threads
    keep = {b for b, n in brand_threads.items() if n >= BRAND_MIN_THREADS}
    for row in conn.execute("SELECT id, brand_candidates FROM threads WHERE subreddit=?",
                            (sub,)).fetchall():
        brands = [b for b in json.loads(row["brand_candidates"]) if b in keep]
        conn.execute("UPDATE threads SET brand_candidates=? WHERE id=?",
                     (json.dumps(brands), row["id"]))
    conn.commit()
    stats["brand_candidates"] = len(keep)
    echo(f"Built {stats['threads']:,} threads from {stats['posts_considered']:,} posts "
         f"(dropped: {stats['duplicate_posts']} duplicate posts, {stats['empty_dropped']} with "
         f"no surviving content; {stats['duplicate_comments']} duplicate comments removed; "
         f"{stats['promo_suspect']} tagged promo_suspect).")
    return stats
