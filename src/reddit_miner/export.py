"""export: write every export format to exports/<sub>/."""

from __future__ import annotations

import csv
import json
import math
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .clean import PLACEHOLDER
from .config import Config
from .prompts import render_prompts
from .stats import compute_stats

HEADER_RESERVE_TOKENS = 300
PAIN_CATEGORIES = ("complaint", "wish", "workaround", "willingness_to_pay", "emotional_trigger",
                   "switching_intent")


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
    head += ["", "## Post", "", t["body"] or "(no text)", "", "## Comments", ""]
    if not t["comments"]:
        head.append("(no comments)")
    blocks = ["\n".join(head)]
    for c in t["comments"]:
        indent = "  " * c["depth"]
        if c["text"] == PLACEHOLDER and c["author"] is None:
            blocks.append(f"{indent}- {PLACEHOLDER}")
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

    A thread that does not fit in the space left starts a new chunk. A thread larger than a
    whole chunk is split at comment boundaries and continued in the next chunk.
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

    for t in threads:
        blocks = thread_blocks(t, sub)
        whole = "\n".join(blocks) + "\n\n---\n"
        if len(whole) + 1 <= budget - used:
            add(whole, t["id"])
            continue
        if len(whole) + 1 <= budget:
            close()
            add(whole, t["id"])
            continue
        # oversized thread: split across chunks at block boundaries
        close()
        cont = f"# {t['title']} (continued)\n\n- Link: {t['url']}\n\n## Comments (continued)\n"
        room = budget - len(cont) - 8
        for block in blocks:
            for piece in (_split_text(block, room) if len(block) > room else [block]):
                if used + len(piece) + 1 > budget:
                    close()
                    add(cont, t["id"])
                add(piece, t["id"])
        close()
    close()
    return chunks


def chunk_header(sub: str, index: int, total: int, chunk: dict, rank: dict[str, int],
                 n_top: int, tokens: int) -> str:
    ranks = sorted(rank[i] for i in chunk["thread_ids"])
    return (
        f"<!-- reddit-miner chunk {index} of {total} for r/{sub} -->\n"
        f"# r/{sub} research chunk {index} of {total}\n\n"
        f"This file contains {len(ranks)} Reddit thread(s) from r/{sub}: rank {ranks[0]} to "
        f"{ranks[-1]} of the top {n_top} by pain score (about {tokens:,} tokens). Each thread "
        "has its link, metadata, the post, then comments indented by reply depth. Authors are "
        f"anonymised hashes. `{PLACEHOLDER}` marks a removed comment kept only to preserve the "
        "reply chain. Pain scores come from phrase matching and are a rough pre-filter, not "
        "analysis. Threads are separated by `---`.\n\n---\n")


def run_export(conn: sqlite3.Connection, cfg: Config, sub: str, min_score: float, top: int,
               echo: Callable[[str], None]) -> dict:
    out = cfg.exports_dir / sub
    (out / "threads_md").mkdir(parents=True, exist_ok=True)
    (out / "chunks").mkdir(parents=True, exist_ok=True)
    (out / "research_pack").mkdir(parents=True, exist_ok=True)
    for stale in [*(out / "threads_md").glob("*.md"), *(out / "chunks").glob("chunk_*.md")]:
        stale.unlink()   # files from an earlier export would otherwise mix with this one

    threads = load_threads(conn, sub, min_score)
    top_threads = threads[:top]

    # 1. threads.jsonl
    with open(out / "threads.jsonl", "w", encoding="utf-8", newline="\n") as fh:
        for t in threads:
            fh.write(json.dumps(t, ensure_ascii=False) + "\n")

    # 2. threads_md/<id>.md
    for t in top_threads:
        (out / "threads_md" / f"{t['id']}.md").write_text(thread_markdown(t, sub),
                                                         encoding="utf-8", newline="\n")

    # 3. chunks/chunk_NNN.md
    chunks = pack_chunks(top_threads, sub, cfg.chunk_tokens)
    rank = {t["id"]: i for i, t in enumerate(top_threads, 1)}
    chunk_sizes = []
    for i, chunk in enumerate(chunks, 1):
        header = chunk_header(sub, i, len(chunks), chunk, rank, len(top_threads),
                              est_tokens(chunk["body"]) + 150)
        text = header + chunk["body"]
        chunk_sizes.append(est_tokens(text))
        (out / "chunks" / f"chunk_{i:03d}.md").write_text(text, encoding="utf-8", newline="\n")

    # 4. pain_candidates.csv
    candidates = [t for t in threads if any(c in t["matched_signals"] for c in PAIN_CATEGORIES)]
    with open(out / "pain_candidates.csv", "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["id", "url", "title", "score", "matched_signals", "comment_count",
                         "snippet"])
        for t in candidates:
            texts = [f"{t['title']}. {t['body']}"] + [c["text"] for c in t["comments"]]
            writer.writerow([t["id"], t["url"], t["title"], f"{t['score']:g}",
                             signals_text(t["matched_signals"]), t["num_comments"],
                             _snippet(t, texts)])

    # 5. research_pack/PROMPTS.md
    (out / "research_pack" / "PROMPTS.md").write_text(render_prompts(sub), encoding="utf-8",
                                                      newline="\n")

    # 6. stats.json
    stats = compute_stats(conn, sub)
    (out / "stats.json").write_text(json.dumps(stats, indent=2, ensure_ascii=False),
                                    encoding="utf-8", newline="\n")

    echo(f"Exported r/{sub} to {out}")
    echo(f"  threads.jsonl: {len(threads):,} threads (score >= {min_score:g})")
    echo(f"  threads_md/: {len(top_threads):,} files (top {top})")
    echo(f"  chunks/: {len(chunks)} file(s), largest about {max(chunk_sizes, default=0):,} "
         f"tokens (limit {cfg.chunk_tokens:,})")
    echo(f"  pain_candidates.csv: {len(candidates):,} rows")
    echo("  research_pack/PROMPTS.md, stats.json")
    return {"dir": out, "threads": len(threads), "top": len(top_threads),
            "chunks": len(chunks), "chunk_tokens": chunk_sizes, "candidates": len(candidates)}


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
