"""Thread mode: download one post and its comment tree from Arctic Shift.

The post and comments go into the existing posts and comments tables through the same
normalisation as subreddit mode (author names are hashed on the way in). The post's
`comments_fetched_at` is left alone, so a subreddit-mode build never picks up a post that was
only downloaded here. Progress lives in `thread_posts` (phase comments -> media -> done), so a paused or crashed
download resumes from the last page or the next image. Images are handled in media.py.
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .api import ArcticShiftClient
from .clean import PLACEHOLDER, assemble_tree, normalise_ws, scrub_mentions
from .config import Config
from .db import now_ts, upsert_comments, upsert_posts
from .fetch import FetchInterrupted, _paginate
from .media import STATUS_TEXT, fetch_media, list_media
from .thread_url import canonical_url

DEFAULT_MAX_COMMENTS = 5000       # thread mode's --max-comments-per-post; 0 = no cap
YOUNG_POST_SEC = 3 * 86400        # the archive can still be filling in posts younger than this


class ThreadFetchError(Exception):
    """A plain-language reason the post could not be downloaded."""


def _retrieved(raw: dict) -> int | None:
    meta = raw.get("_meta") or {}
    for value in (meta.get("retrieved_2nd_on"), raw.get("retrieved_on"),
                  raw.get("retrieved_utc")):
        try:
            if value:
                return int(value)
        except (TypeError, ValueError):
            continue
    return None


def run(conn: sqlite3.Connection, cfg: Config, client: ArcticShiftClient, post_id: str, *,
        max_comments: int = DEFAULT_MAX_COMMENTS, source_url: str | None = None,
        echo: Callable[[str], None] = lambda s: None,
        progress: Callable[[dict], None] | None = None,
        should_stop: Callable[[], bool] | None = None) -> dict:
    """Download (or resume downloading) one post and its comments. Returns summary()."""
    max_comments = max(int(max_comments or 0), 0)
    raw = client.post_by_id(post_id)
    if raw is None:
        raise ThreadFetchError(
            "This post is not in the Arctic Shift archive (yet). Posts younger than about 3 "
            "days may still be missing; check the address or try again later.")
    upsert_posts(conn, [raw], cfg)
    sub = str(raw.get("subreddit") or "").lower()
    expected = int(raw.get("num_comments") or 0)
    wanted = min(expected, max_comments) if max_comments else expected
    now = now_ts()

    state = conn.execute("SELECT * FROM thread_posts WHERE post_id=?", (post_id,)).fetchone()
    resuming = bool(state and state["phase"] in ("comments", "media") and
                    state["max_comments"] == max_comments)
    if resuming:
        echo(f"Resuming the download of {post_id} ({state['comments_fetched']:,} comments so far).")
        conn.execute("UPDATE thread_posts SET archive_retrieved_utc=?, updated_at=? "
                     "WHERE post_id=?", (_retrieved(raw), now, post_id))
    else:
        conn.execute(
            "INSERT INTO thread_posts (post_id, subreddit, source_url, phase, comments_cursor, "
            "comments_fetched, max_comments, capped, archive_retrieved_utc, started_at, "
            "fetched_at, updated_at) VALUES (?, ?, ?, 'comments', NULL, 0, ?, 0, ?, ?, NULL, ?) "
            "ON CONFLICT(post_id) DO UPDATE SET subreddit=excluded.subreddit, "
            "source_url=COALESCE(excluded.source_url, thread_posts.source_url), "
            "phase='comments', comments_cursor=NULL, comments_fetched=0, "
            "max_comments=excluded.max_comments, capped=0, "
            "archive_retrieved_utc=excluded.archive_retrieved_utc, "
            "started_at=excluded.started_at, updated_at=excluded.updated_at",
            (post_id, sub, source_url, max_comments, _retrieved(raw), now, now))
    conn.commit()
    state = conn.execute("SELECT * FROM thread_posts WHERE post_id=?", (post_id,)).fetchone()
    title = raw.get("title") or ""
    echo(f'Post: "{title[:80]}" in r/{sub}, about {expected:,} comments in the archive'
         + (f" (at most {max_comments:,} will be downloaded)." if max_comments and
            expected > max_comments else "."))

    counters = {"fetched": state["comments_fetched"], "pages": 0}

    def report() -> None:
        if progress:
            progress({"phase": "comments", "comments_stored": counters["fetched"],
                      "comments_expected": wanted, "pages_fetched": counters["pages"],
                      "fraction": min(0.99, counters["fetched"] / wanted) if wanted else 0.0,
                      "subreddit": sub, "post_id": post_id})

    def on_page(rows: list[dict], cursor: int) -> bool:
        upsert_comments(conn, rows, cfg)
        counters["fetched"] += len(rows)
        counters["pages"] += 1
        conn.execute("UPDATE thread_posts SET comments_cursor=?, comments_fetched=?, "
                     "updated_at=? WHERE post_id=?",
                     (cursor, counters["fetched"], now_ts(), post_id))
        conn.commit()     # rows and checkpoint land in the same transaction
        echo(f"  comments: {counters['fetched']:,} downloaded")
        report()
        if should_stop and should_stop():
            raise FetchInterrupted()
        return bool(max_comments) and counters["fetched"] >= max_comments

    if state["phase"] == "comments":
        report()
        _paginate(client, "comments", {"link_id": post_id}, state["comments_cursor"], on_page)
        capped = bool(max_comments) and counters["fetched"] >= max_comments
        conn.execute("UPDATE thread_posts SET phase='media', comments_cursor=NULL, capped=?, "
                     "updated_at=? WHERE post_id=?", (int(capped), now_ts(), post_id))
        conn.commit()

    def media_progress(done: int, total: int) -> None:
        if progress:
            progress({"phase": "media", "comments_stored": counters["fetched"],
                      "comments_expected": wanted, "pages_fetched": counters["pages"],
                      "media_done": done, "media_total": total, "fraction": 0.99,
                      "subreddit": sub, "post_id": post_id})

    fetch_media(conn, cfg, raw, post_id, sub, echo=echo, progress=media_progress,
                should_stop=should_stop)
    conn.execute("UPDATE thread_posts SET phase='done', fetched_at=?, updated_at=? "
                 "WHERE post_id=?", (now_ts(), now_ts(), post_id))
    conn.commit()
    result = summary(conn, post_id)
    echo(f"Done: {result['stats']['comments_stored']:,} comments stored, "
         f"{result['stats']['comments_kept']:,} after cleaning, "
         f"tree depth {result['stats']['max_depth']}.")
    return result


# ---- reading a downloaded thread -----------------------------------------------------------

def _duplicates(rows: list[dict]) -> set[str]:
    """Exact duplicates inside this thread: same author, same text (earliest copy is kept)."""
    seen: set[bytes] = set()
    dups: set[str] = set()
    for r in sorted(rows, key=lambda r: (r["created_utc"], r["id"])):
        if r["is_deleted"] or r["is_bot"] or not r["body"]:
            continue
        text = normalise_ws(r["body"])
        key = hashlib.md5(f"{r['author_hash'] or ''}\x1f{text}".encode("utf-8")).digest()
        if key in seen:
            dups.add(r["id"])
        else:
            seen.add(key)
    return dups


def load_tree(conn: sqlite3.Connection, post_id: str) -> list[dict]:
    """The cleaned comment tree, depth-first: the same rules as subreddit mode (bots dropped,
    deleted text never shown, '[deleted parent]' placeholders kept, u/name mentions scrubbed).
    Each node also gets `is_op` and `reply_count` (direct replies that survived cleaning)."""
    rows = [dict(r) for r in conn.execute(
        "SELECT id, parent_id, body, is_deleted, is_bot, author_hash, score, created_utc "
        "FROM comments WHERE link_id=?", ("t3_" + post_id,))]
    op = conn.execute("SELECT author_hash FROM posts WHERE id=?", (post_id,)).fetchone()
    op_hash = op["author_hash"] if op else None
    tree = assemble_tree(rows, _duplicates(rows))
    parents = {r["id"]: r["parent_id"] for r in rows}
    kept = {c["id"] for c in tree}
    replies: dict[str, int] = {}
    for c in tree:
        parent = parents.get(c["id"], "")
        if parent.startswith("t1_") and parent[3:] in kept:
            replies[parent[3:]] = replies.get(parent[3:], 0) + 1
    for c in tree:
        c["is_op"] = bool(op_hash) and c["author"] == op_hash
        c["reply_count"] = replies.get(c["id"], 0)
        parent = parents.get(c["id"], "")
        c["parent"] = parent[3:] if parent.startswith("t1_") and parent[3:] in kept else None
    return tree


def summary(conn: sqlite3.Connection, post_id: str, now: int | None = None) -> dict | None:
    """What the Thread screen and `thread fetch` show about a downloaded post."""
    post = conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
    if post is None:
        return None
    state = conn.execute("SELECT * FROM thread_posts WHERE post_id=?", (post_id,)).fetchone()
    now = now if now is not None else now_ts()
    tree = load_tree(conn, post_id)
    kept = [c for c in tree if not c["placeholder"]]
    stored = conn.execute("SELECT COUNT(*) FROM comments WHERE link_id=?",
                          ("t3_" + post_id,)).fetchone()[0]
    removed = conn.execute("SELECT COUNT(*) FROM comments WHERE link_id=? AND is_deleted=1",
                           ("t3_" + post_id,)).fetchone()[0]
    sub = post["subreddit"]
    title = scrub_mentions(normalise_ws(post["title"]))
    if post["body_deleted"]:
        body = "[deleted]"
    else:
        body = scrub_mentions(normalise_ws(post["body"])) if post["body"] else ""
    return {
        "post": {
            "id": post_id, "subreddit": sub, "title": title, "body": body,
            "flair": post["flair"], "score": post["score"],
            "num_comments": post["num_comments"], "created_utc": post["created_utc"],
            "url": canonical_url(sub, post_id), "link": post["url"],
            "author": post["author_hash"],
        },
        "stats": {
            "comments_in_archive": post["num_comments"],
            "comments_stored": stored,
            "comments_kept": len(kept),
            "placeholders": len(tree) - len(kept),
            "removed_or_deleted": removed,
            "max_depth": max((c["depth"] for c in tree), default=-1) + 1,
            "top_level": sum(1 for c in tree if c["depth"] == 0),
            "op_replies": sum(1 for c in kept if c["is_op"]),
            "coverage_pct": round(100 * stored / post["num_comments"], 1)
            if post["num_comments"] else None,
            "max_comments": state["max_comments"] if state else None,
            "capped": bool(state and state["capped"]),
            "complete": bool(state and state["phase"] == "done") or
            bool(post["comments_fetched_at"]),
            "fetched_at": (state["fetched_at"] if state else None) or post["comments_fetched_at"],
            "archive_retrieved_utc": state["archive_retrieved_utc"] if state else None,
            "young": now - post["created_utc"] < YOUNG_POST_SEC,
        },
        "media": [media_view(m) for m in list_media(conn, post_id)],
    }


MEDIA_FIELDS = ("position", "kind", "url", "downloaded_from", "local_path", "width", "height",
                "caption", "mime", "bytes", "status", "error")


def media_view(row: dict) -> dict:
    view = {k: row[k] for k in MEDIA_FIELDS}
    view["status_text"] = STATUS_TEXT.get(row["status"], row["status"])
    return view


# ---- thread.md -----------------------------------------------------------------------------

def _date(ts: int | None) -> str:
    if not ts:
        return "unknown"
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def comment_url(sub: str, post_id: str, comment_id: str) -> str:
    return f"https://www.reddit.com/r/{sub}/comments/{post_id}/_/{comment_id}/"


def thread_markdown(info: dict, tree: list[dict], media_prefix: str = "media/") -> str:
    """The readable thread: post, then every comment indented by depth."""
    p, s = info["post"], info["stats"]
    lines = [
        f"# {p['title']}",
        "",
        f"- Link: {p['url']}",
        f"- Subreddit: r/{p['subreddit']} | Flair: {p['flair'] or 'none'} | "
        f"Posted: {_date(p['created_utc'])}",
        f"- Upvotes: {p['score']:,} | Comments in the archive: {p['num_comments']:,} | "
        f"Downloaded: {s['comments_stored']:,} | After cleaning: {s['comments_kept']:,} | "
        f"Tree depth: {s['max_depth']}",
        f"- Source: Arctic Shift archive"
        + (f", saved {_date(s['archive_retrieved_utc'])}" if s["archive_retrieved_utc"] else "")
        + ". Scores are snapshots from then.",
    ]
    if s["capped"]:
        lines.append(f"- Only the first {s['max_comments']:,} comments (by time) were downloaded.")
    if s["young"]:
        lines.append("- This post is less than 3 days old; the archive may be incomplete.")
    media = info.get("media") or []
    if p["link"] and not any(p["link"] in (m["url"], m["downloaded_from"]) for m in media):
        lines.append(f"- Linked content: {p['link']}")
    body = p["body"]
    empty = "(no text; see the images below)" if media else "(no text: title or link only)"
    lines += ["", "## Post", "",
              "(the post text was removed or deleted)" if body == "[deleted]" else body or empty,
              ""]
    if media:
        lines += ["## Images", ""]
        for m in media:
            what = {"video_thumbnail": "Video thumbnail (the video itself is not downloaded)",
                    "preview": "Preview image"}.get(m["kind"], f"Image {m['position']}")
            caption = f" - {m['caption']}" if m["caption"] else ""
            if m["status"] == "ok":
                size = f"{m['width']}x{m['height']}, " if m["width"] and m["height"] else ""
                name = Path(m["local_path"]).name
                lines.append(f"{m['position']}. ![{m['caption'] or what}]({media_prefix}{name}){caption}"
                             f" ({size}source: {m['downloaded_from']})")
            else:
                lines.append(f"{m['position']}. {what}{caption}: {m['status_text']}"
                             + (f" ({m['error']})" if m["error"] else "") + f". {m['url']}")
        lines.append("")
    lines += ["## Comments", ""]
    if not tree:
        lines.append("(no comments)")
    for c in tree:
        indent = "  " * c["depth"]
        if c["placeholder"]:
            lines.append(f"{indent}- {PLACEHOLDER}")
            continue
        who = f"**{c['author'] or 'unknown'}**" + (" (OP)" if c["is_op"] else "")
        link = comment_url(p["subreddit"], p["id"], c["id"])
        text = c["text"].split("\n")
        body_text = "\n".join([text[0]] + [f"{indent}  {ln}" if ln else "" for ln in text[1:]])
        lines.append(f"{indent}- {who} · score {c['score']} · [{c['id']}]({link}): {body_text}")
    return "\n".join(lines) + "\n"


def thread_dir(cfg: Config, sub: str, post_id: str) -> Path:
    return cfg.exports_dir / sub / "analyses" / post_id


def write_thread_md(conn: sqlite3.Connection, cfg: Config, post_id: str) -> Path:
    info = summary(conn, post_id)
    if info is None:
        raise ThreadFetchError("That post has not been downloaded yet.")
    out = thread_dir(cfg, info["post"]["subreddit"], post_id)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "thread.md"
    path.write_text(thread_markdown(info, load_tree(conn, post_id)), encoding="utf-8")
    return path
