"""stats: counts, coverage, removed/deleted share and aggregated signals for a subreddit."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter

from .db import now_ts
from .extract import money_label
from .fetch import coverage, fmt_ts

BRAND_NOTE = "heuristic, low confidence: capitalised phrases seen in 3+ threads, not verified"
_WORD = re.compile(r"[A-Za-z0-9'’]+")


def _pct(part: int, whole: int) -> float:
    return round(100.0 * part / whole, 1) if whole else 0.0


def question_types(titles: list[str], top: int = 10) -> list[dict]:
    """Most common title openers (first two words), e.g. 'what is', 'what's something'."""
    counts: Counter[str] = Counter()
    for title in titles:
        words = _WORD.findall(title.lower().replace("’", "'"))[:2]
        if words:
            counts[" ".join(words)] += 1
    total = sum(counts.values())
    return [{"opener": opener, "count": n, "share_pct": _pct(n, total)}
            for opener, n in counts.most_common(top)]


def compute_stats(conn: sqlite3.Connection, sub: str) -> dict:
    posts = conn.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(body_deleted), 0) AS deleted, MIN(created_utc) AS "
        "first, MAX(created_utc) AS last FROM posts WHERE subreddit=?", (sub,)).fetchone()
    comments = conn.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(is_deleted), 0) AS deleted FROM comments "
        "WHERE subreddit=?", (sub,)).fetchone()
    with_comments = conn.execute(
        "SELECT COUNT(*) FROM posts WHERE subreddit=? AND comments_fetched_at IS NOT NULL",
        (sub,)).fetchone()[0]

    phrase_hits: Counter[tuple[str, str]] = Counter()
    phrase_threads: Counter[tuple[str, str]] = Counter()
    domain_links: Counter[str] = Counter()
    domain_threads: Counter[str] = Counter()
    money: Counter[str] = Counter()
    brands: Counter[str] = Counter()
    n_threads = n_promo = 0
    for row in conn.execute(
            "SELECT matched_signals, promo_suspect, domains, money_mentions, brand_candidates "
            "FROM threads WHERE subreddit=?", (sub,)):
        n_threads += 1
        n_promo += row["promo_suspect"]
        for category, phrases in json.loads(row["matched_signals"] or "{}").items():
            for phrase, n in phrases.items():
                phrase_hits[(category, phrase)] += n
                phrase_threads[(category, phrase)] += 1
        for domain, n in json.loads(row["domains"] or "{}").items():
            domain_links[domain] += n
            domain_threads[domain] += 1
        for mention in json.loads(row["money_mentions"] or "[]"):
            money[money_label(mention)] += 1
        brands.update(json.loads(row["brand_candidates"] or "[]"))

    cov = None
    if posts["n"]:
        cov = coverage(conn, sub, posts["first"], posts["last"] + 1)
    removed_by = {r["removed_by"]: r["n"] for r in conn.execute(
        "SELECT removed_by, COUNT(*) AS n FROM posts WHERE subreddit=? AND removed_by IS NOT NULL "
        "GROUP BY removed_by ORDER BY n DESC", (sub,))}
    titles = [r["title"] for r in conn.execute(
        "SELECT title FROM posts WHERE subreddit=? AND title IS NOT NULL AND title!='[deleted]'",
        (sub,))]
    return {
        "subreddit": sub,
        "generated_utc": now_ts(),
        "counts": {"posts": posts["n"], "posts_with_comments_fetched": with_comments,
                   "comments": comments["n"], "threads": n_threads},
        "coverage": {
            "first_post_utc": posts["first"], "last_post_utc": posts["last"],
            "days": [{"date": d["date"], "posts": d["posts"]} for d in cov["days"]] if cov else [],
            "low_days": cov["low_days"] if cov else [],
            "recent_low_days": cov["recent_low_days"] if cov else [],
        },
        "removed_or_deleted_pct": {"posts": _pct(posts["deleted"], posts["n"]),
                                   "comments": _pct(comments["deleted"], comments["n"])},
        "removed_posts": {"count": posts["deleted"], "by": removed_by},
        "promo_suspect": {"threads": n_promo, "share_pct": _pct(n_promo, n_threads)},
        "top_signal_phrases": [
            {"category": c, "phrase": p, "hits": n, "threads": phrase_threads[(c, p)]}
            for (c, p), n in sorted(phrase_hits.items(), key=lambda kv: (-kv[1], kv[0]))[:25]],
        "top_domains": [{"domain": d, "links": n, "threads": domain_threads[d]}
                        for d, n in sorted(domain_links.items(),
                                           key=lambda kv: (-kv[1], kv[0]))[:20]],
        "top_money_amounts": [{"amount": a, "mentions": n}
                              for a, n in sorted(money.items(),
                                                 key=lambda kv: (-kv[1], kv[0]))[:20]],
        "top_brand_candidates": {
            "note": BRAND_NOTE,
            "items": [{"phrase": b, "threads": n}
                      for b, n in sorted(brands.items(), key=lambda kv: (-kv[1], kv[0]))[:20]]},
        "question_types": question_types(titles),
    }


def format_stats(s: dict) -> list[str]:
    c, cov = s["counts"], s["coverage"]
    lines = [
        f"Stats for r/{s['subreddit']}",
        f"  posts: {c['posts']:,} ({c['posts_with_comments_fetched']:,} with comments fetched)",
        f"  comments: {c['comments']:,}",
        f"  threads built: {c['threads']:,}",
        f"  date coverage: {fmt_ts(cov['first_post_utc'])} to {fmt_ts(cov['last_post_utc'])} "
        f"({len(cov['days'])} days)",
        f"  removed/deleted: {s['removed_or_deleted_pct']['posts']}% of posts, "
        f"{s['removed_or_deleted_pct']['comments']}% of comments",
        f"  promo_suspect threads: {s['promo_suspect']['threads']:,} "
        f"({s['promo_suspect']['share_pct']}%)",
    ]
    if cov["low_days"]:
        lines.append(f"  WARNING: suspiciously few posts on: {', '.join(cov['low_days'])}")
    if cov["recent_low_days"]:
        lines.append("  WARNING: the most recent day(s) look incomplete; the archive can lag "
                     "by 1 to 3 days.")
    if not c["threads"]:
        lines.append("  (no threads yet: run `build` to see signals, domains and brands)")

    def section(title: str, rows: list[str]) -> None:
        lines.append("")
        lines.append(title)
        lines.extend(f"  {r}" for r in rows) if rows else lines.append("  (none)")

    section("Top signal phrases (hits / threads)",
            [f"{p['hits']:>5} / {p['threads']:<5} {p['category']}: \"{p['phrase']}\""
             for p in s["top_signal_phrases"]])
    section("Top 20 linked domains (links / threads)",
            [f"{d['links']:>5} / {d['threads']:<5} {d['domain']}" for d in s["top_domains"]])
    section("Top money amounts (mentions)",
            [f"{m['mentions']:>5}  {m['amount']}" for m in s["top_money_amounts"]])
    section(f"Top brand candidates ({BRAND_NOTE})",
            [f"{b['threads']:>5} threads  {b['phrase']}"
             for b in s["top_brand_candidates"]["items"]])
    section("Question types (most common title openers)",
            [f"{q['count']:>5}  {q['share_pct']:>5}%  {q['opener']}" for q in s["question_types"]])
    return lines
