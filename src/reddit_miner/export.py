"""export: write every export format to exports/<sub>/."""

from __future__ import annotations

import csv
import json
import math
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .clean import PLACEHOLDER
from .config import Config
from .prompts import render_prompts
from .signals import _phrase_pattern
from .stats import compute_stats

HEADER_RESERVE_TOKENS = 300
LOOKAHEAD = 400          # how far down the ranking a chunk looks for threads that fit
MIN_FILL_CHARS = 1200    # with less free space than this a chunk counts as full
PAIN_CATEGORIES = ("complaint", "wish", "workaround", "willingness_to_pay", "emotional_trigger",
                   "switching_intent")


PARENT_OMITTED = "[parent omitted]"
COMPACT_DEFAULT = 40              # comments kept per thread by a compact export
COMPACT_AUTO_COMMENTS = 20_000    # projects with more comments than this export compact by default


def compact_default(conn: sqlite3.Connection, sub: str) -> int:
    """0 (full export) for normal projects, 40 for projects with more than 20,000 comments."""
    n = conn.execute("SELECT COUNT(*) FROM comments WHERE subreddit=?", (sub,)).fetchone()[0]
    return COMPACT_DEFAULT if n > COMPACT_AUTO_COMMENTS else 0


def op_hashes(conn: sqlite3.Connection, sub: str) -> dict[str, str | None]:
    return {r["id"]: r["author_hash"] for r in conn.execute(
        "SELECT id, author_hash FROM posts WHERE subreddit=?", (sub,))}


def compact_thread(t: dict, keep_top: int, op_hash: str | None) -> dict:
    """A smaller copy of a thread: the post, the top `keep_top` comments by score, every reply
    by the OP and every comment that matched a signal phrase.

    The reply structure is kept. Where a kept comment's parent was left out, one
    '[parent omitted]' line stands in for it. The copy carries comments_shown/comments_total.
    """
    comments = t["comments"]
    real = [i for i, c in enumerate(comments) if c["author"] is not None or c["text"] != PLACEHOLDER]
    keep = set(sorted(real, key=lambda i: (-(comments[i]["score"] or 0), i))[:max(keep_top, 0)])
    phrases = [p for cat, hits in t["matched_signals"].items() if cat != "noise_filter" for p in hits]
    pattern = re.compile("|".join(_phrase_pattern(p) for p in phrases), re.IGNORECASE) \
        if phrases else None
    for i in real:
        c = comments[i]
        if (op_hash and c["author"] == op_hash) or (pattern and pattern.search(c["text"])):
            keep.add(i)

    out: list[dict] = []
    stack: list[dict] = []           # ancestors of the current comment
    marker_depth: dict[str, int] = {}
    for i, c in enumerate(comments):
        while stack and stack[-1]["depth"] >= c["depth"]:
            stack.pop()
        parent = stack[-1] if stack else None
        entry = {"id": c["id"], "depth": c["depth"], "kept": i in keep, "new_depth": 0,
                 "deleted": i not in real}
        if entry["kept"]:
            if parent is None:
                depth = 0
            elif parent["kept"]:
                depth = parent["new_depth"] + 1
            else:
                if parent["id"] not in marker_depth:
                    base = next((s["new_depth"] + 1 for s in reversed(stack) if s["kept"]), 0)
                    marker_depth[parent["id"]] = base
                    out.append({"id": parent["id"], "author": None, "depth": base, "score": None,
                                "text": PLACEHOLDER if parent["deleted"] else PARENT_OMITTED})
                depth = marker_depth[parent["id"]] + 1
            entry["new_depth"] = depth
            out.append({**c, "depth": depth})
        stack.append(entry)
    return {**t, "comments": out, "comments_shown": len(keep), "comments_total": len(real)}


def est_tokens(text: str) -> int:
    """Simple token estimate: characters / 4."""
    return math.ceil(len(text) / 4)


def _date(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


def load_threads(conn: sqlite3.Connection, sub: str, min_score: float) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM threads WHERE subreddit=? AND score>=? "
        "ORDER BY score DESC, created_utc DESC, id", (sub, min_score)).fetchall()
    threads = []
    for r in rows:
        threads.append({
            "id": r["id"], "url": r["url"], "title": r["title"], "body": r["body"],
            "flair": r["flair"], "score": r["score"],
            "score_breakdown": json.loads(r["score_breakdown"]),
            "num_comments": r["num_comments"],
            "created": datetime.fromtimestamp(r["created_utc"], tz=timezone.utc)
                               .strftime("%Y-%m-%dT%H:%M:%SZ"),
            "matched_signals": json.loads(r["matched_signals"]),
            "promo_suspect": bool(r["promo_suspect"]),
            "op_reply_count": r["op_reply_count"],
            "domains": json.loads(r["domains"]),
            "money_mentions": json.loads(r["money_mentions"]),
            "brand_candidates": json.loads(r["brand_candidates"]),
            "comments": json.loads(r["comments"]),
        })
        if r["removed_by"]:   # only present for posts kept with fetch --keep-mod-removed
            threads[-1]["removed_by"] = r["removed_by"]
    return threads


def signals_text(matched: dict) -> str:
    parts = []
    for category, phrases in matched.items():
        items = ", ".join(p if n == 1 else f"{p} x{n}" for p, n in phrases.items())
        parts.append(f"{category}: {items}")
    return "; ".join(parts)


def thread_blocks(t: dict, sub: str) -> list[str]:
    """Markdown for one thread as blocks: [header + post, comment, comment, ...]."""
    b = t["score_breakdown"]
    head = [
        f"# {t['title']}",
        "",
        f"- Link: {t['url']}",
        f"- Subreddit: r/{sub} | Flair: {t['flair'] or 'none'} | Posted: {t['created'][:10]}",
        f"- Pain score: {t['score']:g} | Upvotes: {b['upvotes']} | Comments: "
        f"{t['num_comments']} | OP replies: {t['op_reply_count']}",
        f"- Matched signals: {signals_text(t['matched_signals']) or 'none'}",
    ]
    if t["promo_suspect"]:
        head.append("- Promo suspect: yes (matched the noise filter)")
    if t.get("removed_by"):
        head.append(f"- Removed by: {t['removed_by']} (post text kept because comments survive)")
    if "comments_total" in t:
        head.append(f"- Showing {t['comments_shown']:,} of {t['comments_total']:,} comments "
                    "(compact export: top comments by score, OP replies and signal matches)")
    head += ["", "## Post", "", t["body"] or "(no text)", "", "## Comments", ""]
    if not t["comments"]:
        head.append("(no comments)")
    blocks = ["\n".join(head)]
    for c in t["comments"]:
        indent = "  " * c["depth"]
        if c["author"] is None and c["text"] in (PLACEHOLDER, PARENT_OMITTED):
            blocks.append(f"{indent}- {c['text']}")
            continue
        label = f"**{c['author'] or 'unknown'}** (score {c['score']})"
        lines = c["text"].split("\n")
        text = "\n".join([lines[0]] + [f"{indent}  {ln}" if ln else "" for ln in lines[1:]])
        blocks.append(f"{indent}- {label}: {text}")
    return blocks


def thread_markdown(t: dict, sub: str) -> str:
    return "\n".join(thread_blocks(t, sub)) + "\n"


def _split_text(text: str, limit_chars: int) -> list[str]:
    return [text[i:i + limit_chars] for i in range(0, len(text), limit_chars)]


def pack_chunks(threads: list[dict], sub: str, chunk_tokens: int) -> list[dict]:
    """Pack threads (already in rank order) into chunks that stay under chunk_tokens.

    Each chunk starts with the best-ranked thread not yet placed; the space left is then
    filled with the next-ranked threads that still fit whole, so chunks are well filled. A
    thread larger than a whole chunk is split at comment boundaries and continued.
    Returns [{"body": str, "thread_ids": [...]}].
    """
    budget = (chunk_tokens - HEADER_RESERVE_TOKENS) * 4   # characters available for threads
    if budget <= 0:
        raise ValueError("chunk_tokens is too small (must be well above 300)")
    chunks: list[dict] = []
    parts: list[str] = []
    ids: list[str] = []
    used = 0

    def close() -> None:
        nonlocal parts, ids, used
        if parts:
            chunks.append({"body": "\n".join(parts), "thread_ids": ids})
        parts, ids, used = [], [], 0

    def add(piece: str, thread_id: str) -> None:
        nonlocal used
        parts.append(piece)
        used += len(piece) + 1
        if thread_id not in ids:
            ids.append(thread_id)

    items = []
    for t in threads:
        blocks = thread_blocks(t, sub)
        items.append((t, blocks, "\n".join(blocks) + "\n\n---\n"))
    placed = [False] * len(items)

    def fill(start: int) -> None:
        """Use the space left in the open chunk for the next-ranked threads that still fit."""
        for j in range(start, min(len(items), start + LOOKAHEAD)):
            if budget - used < MIN_FILL_CHARS:
                return
            if not placed[j] and len(items[j][2]) + 1 <= budget - used:
                add(items[j][2], items[j][0]["id"])
                placed[j] = True

    for i, (t, blocks, whole) in enumerate(items):
        if placed[i]:
            continue
        placed[i] = True
        if len(whole) + 1 <= budget:
            add(whole, t["id"])
        else:   # oversized thread: split across chunks at block boundaries
            cont = (f"# {t['title']} (continued)\n\n- Link: {t['url']}\n\n"
                    "## Comments (continued)\n")
            room = budget - len(cont) - 8
            for block in blocks:
                for piece in (_split_text(block, room) if len(block) > room else [block]):
                    if used + len(piece) + 1 > budget:
                        close()
                        add(cont, t["id"])
                    add(piece, t["id"])
            if used + 6 <= budget:
                add("\n---\n", t["id"])
        fill(i + 1)
        close()
    return chunks


def _rank_ranges(ranks: list[int]) -> str:
    """[1, 2, 3, 7, 9, 10] -> '1-3, 7, 9-10'."""
    out, start, prev = [], ranks[0], ranks[0]
    for r in ranks[1:] + [None]:
        if r is not None and r == prev + 1:
            prev = r
            continue
        out.append(str(start) if start == prev else f"{start}-{prev}")
        if r is not None:
            start = prev = r
    return ", ".join(out)


def chunk_header(sub: str, index: int, total: int, chunk: dict, rank: dict[str, int],
                 n_top: int, tokens: int) -> str:
    ranks = sorted(rank[i] for i in chunk["thread_ids"])
    return (
        f"<!-- reddit-miner chunk {index} of {total} for r/{sub} -->\n"
        f"# r/{sub} research chunk {index} of {total}\n\n"
        f"This file contains {len(ranks)} Reddit thread(s) from r/{sub}, ranked "
        f"{_rank_ranges(ranks)} of the top {n_top} by pain score (about {tokens:,} tokens). "
        "Each thread "
        "has its link, metadata, the post, then comments indented by reply depth. Authors are "
        f"anonymised hashes. `{PLACEHOLDER}` marks a removed comment kept only to preserve the "
        "reply chain. Pain scores come from phrase matching and are a rough pre-filter, not "
        "analysis. Threads are separated by `---`.\n\n---\n")


FORMATS = ("threads_jsonl", "threads_md", "chunks", "pain_candidates", "prompts", "stats")


def select_threads(conn: sqlite3.Connection, sub: str, min_score: float, top: int,
                   compact: int | None = None, thread_ids: list[str] | None = None
                   ) -> tuple[list[dict], list[dict], int]:
    """(all threads >= min_score, the threads for threads_md/chunks, compact N actually used).

    compact=None means automatic: 40 for projects with more than 20,000 comments, else off.
    With compact on, every returned thread is the compact copy; the full threads are kept
    only for the pain-candidate snippets, which the caller reads before compaction.
    """
    keep = compact_default(conn, sub) if compact is None else max(int(compact), 0)
    threads = load_threads(conn, sub, min_score)
    if thread_ids is not None:
        wanted = set(thread_ids)
        top_threads = [t for t in load_threads(conn, sub, -1e18) if t["id"] in wanted]
    else:
        top_threads = threads[:top]
    if keep:
        ops = op_hashes(conn, sub)
        done = {t["id"]: compact_thread(t, keep, ops.get(t["id"])) for t in threads}
        top_threads = [done.get(t["id"]) or compact_thread(t, keep, ops.get(t["id"]))
                       for t in top_threads]
        threads = [done[t["id"]] for t in threads]
    return threads, top_threads, keep


def preview_export(conn: sqlite3.Connection, cfg: Config, sub: str, min_score: float, top: int,
                   compact: int | None = None, thread_ids: list[str] | None = None) -> dict:
    """What an export with these options would produce, without writing anything."""
    threads, top_threads, keep = select_threads(conn, sub, min_score, top, compact, thread_ids)
    chunks = pack_chunks(top_threads, sub, cfg.chunk_tokens)
    return {
        "compact": keep, "threads": len(threads), "top": len(top_threads), "chunks": len(chunks),
        "chunk_tokens": sum(est_tokens(c["body"]) + 150 for c in chunks),
        "jsonl_tokens": sum(est_tokens(json.dumps(t, ensure_ascii=False)) for t in threads),
        "comments_shown": sum(t.get("comments_shown", t["num_comments"]) for t in top_threads),
        "comments_total": sum(t["num_comments"] for t in top_threads),
        "chunk_token_limit": cfg.chunk_tokens,
    }


def run_export(conn: sqlite3.Connection, cfg: Config, sub: str, min_score: float, top: int,
               echo: Callable[[str], None], formats: set[str] | None = None,
               thread_ids: list[str] | None = None, compact: int | None = None) -> dict:
    """Write the export files. `formats` limits which ones (default: all six).

    With `thread_ids` (a hand-picked research pack), threads_md/ and chunks/ contain exactly
    those threads instead of the top N. `compact` keeps only the top N comments per thread
    (plus OP replies and signal matches) in threads.jsonl, threads_md/ and chunks/;
    None = automatic (on for projects with more than 20,000 comments), 0 = off.
    """
    formats = set(FORMATS) if formats is None else set(formats)
    unknown = formats - set(FORMATS)
    if unknown:
        raise ValueError(f"unknown export format: {', '.join(sorted(unknown))}")
    out = cfg.exports_dir / sub
    for folder in ("threads_md", "chunks", "research_pack"):
        (out / folder).mkdir(parents=True, exist_ok=True)

    full_threads = load_threads(conn, sub, min_score) if "pain_candidates" in formats else []
    threads, top_threads, keep = select_threads(conn, sub, min_score, top, compact, thread_ids)
    top_label = (f"{len(top_threads)} picked for the research pack" if thread_ids is not None
                 else f"top {top}")
    result: dict = {"dir": out, "threads": len(threads), "top": len(top_threads),
                    "formats": sorted(formats), "compact": keep}
    echo(f"Exporting r/{sub} to {out}")
    if keep:
        shown = sum(t["comments_shown"] for t in top_threads)
        total = sum(t["comments_total"] for t in top_threads)
        echo(f"  compact: top {keep} comments per thread plus OP replies and signal matches "
             f"({shown:,} of {total:,} comments in the top threads)")

    if "threads_jsonl" in formats:
        with open(out / "threads.jsonl", "w", encoding="utf-8", newline="\n") as fh:
            for t in threads:
                fh.write(json.dumps(t, ensure_ascii=False) + "\n")
        echo(f"  threads.jsonl: {len(threads):,} threads (score >= {min_score:g})")

    if "threads_md" in formats:
        for stale in (out / "threads_md").glob("*.md"):
            stale.unlink()   # files from an earlier export would otherwise mix with this one
        for t in top_threads:
            (out / "threads_md" / f"{t['id']}.md").write_text(thread_markdown(t, sub),
                                                             encoding="utf-8", newline="\n")
        echo(f"  threads_md/: {len(top_threads):,} files ({top_label})")

    if "chunks" in formats:
        for stale in (out / "chunks").glob("chunk_*.md"):
            stale.unlink()
        chunks = pack_chunks(top_threads, sub, cfg.chunk_tokens)
        rank = {t["id"]: i for i, t in enumerate(top_threads, 1)}
        chunk_sizes = []
        for i, chunk in enumerate(chunks, 1):
            header = chunk_header(sub, i, len(chunks), chunk, rank, len(top_threads),
                                  est_tokens(chunk["body"]) + 150)
            text = header + chunk["body"]
            chunk_sizes.append(est_tokens(text))
            (out / "chunks" / f"chunk_{i:03d}.md").write_text(text, encoding="utf-8",
                                                              newline="\n")
        result.update(chunks=len(chunks), chunk_tokens=chunk_sizes)
        echo(f"  chunks/: {len(chunks)} file(s), about {sum(chunk_sizes):,} tokens in total, "
             f"largest about {max(chunk_sizes, default=0):,} (limit {cfg.chunk_tokens:,})")

    if "pain_candidates" in formats:
        candidates = [t for t in full_threads
                      if any(c in t["matched_signals"] for c in PAIN_CATEGORIES)]
        with open(out / "pain_candidates.csv", "w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["id", "url", "title", "score", "matched_signals", "comment_count",
                             "snippet"])
            for t in candidates:
                texts = [f"{t['title']}. {t['body']}"] + [c["text"] for c in t["comments"]]
                writer.writerow([t["id"], t["url"], t["title"], f"{t['score']:g}",
                                 signals_text(t["matched_signals"]), t["num_comments"],
                                 _snippet(t, texts)])
        result["candidates"] = len(candidates)
        echo(f"  pain_candidates.csv: {len(candidates):,} rows")

    if "prompts" in formats:
        (out / "research_pack" / "PROMPTS.md").write_text(render_prompts(sub), encoding="utf-8",
                                                          newline="\n")
        echo("  research_pack/PROMPTS.md")

    if "stats" in formats:
        stats = compute_stats(conn, sub)
        (out / "stats.json").write_text(json.dumps(stats, indent=2, ensure_ascii=False),
                                        encoding="utf-8", newline="\n")
        echo("  stats.json")
    return result


def _snippet(t: dict, texts: list[str], width: int = 200) -> str:
    """One line around the first matched phrase; falls back to the start of the post."""
    phrases = [p for c in PAIN_CATEGORIES for p in t["matched_signals"].get(c, {})]
    for text in texts:
        low = text.lower().replace("’", "'")
        positions = [pos for pos in (low.find(p) for p in phrases) if pos >= 0]
        if positions:
            start = max(0, min(positions) - width // 3)
            snippet = " ".join(text[start:start + width].split())
            return ("..." if start else "") + snippet + ("..." if start + width < len(text)
                                                         else "")
    return " ".join(texts[0].split())[:width]
