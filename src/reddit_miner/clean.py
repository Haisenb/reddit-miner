"""Cleaning rules and comment-tree reconstruction."""

from __future__ import annotations

import re

from .db import strip_prefix

PLACEHOLDER = "[deleted parent]"

_SPACES = re.compile(r"[ \t ]+")
_BLANK_LINES = re.compile(r"\n{3,}")
_MENTION = re.compile(r"(?<![A-Za-z0-9])/?u/[A-Za-z0-9_-]+")
MENTION_PLACEHOLDER = "u/[user]"


def scrub_mentions(text: str) -> str:
    """Replace typed user mentions (u/SomeName, /u/SomeName) so no username survives in text."""
    return _MENTION.sub(MENTION_PLACEHOLDER, text)


def normalise_ws(text: str | None) -> str:
    """Whitespace normalisation only: the wording is never changed."""
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = "\n".join(_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    return _BLANK_LINES.sub("\n\n", text).strip()


def assemble_tree(comments: list[dict], duplicate_ids: frozenset[str] | set[str] = frozenset()
                  ) -> list[dict]:
    """Rebuild a thread's comment tree from parent_id and return it flattened, depth-first.

    Input rows need: id, parent_id, body, is_deleted, is_bot, author_hash, score, created_utc.
    Rules:
      - bot comments are dropped together with the replies to them;
      - deleted/removed or empty comments are dropped, unless a reply survives underneath, in
        which case they stay as a text-less, author-less '[deleted parent]' placeholder;
      - exact duplicates (ids in duplicate_ids) are dropped unless a reply survives underneath;
      - comments whose parent is not in the data are attached at the top level.
    Each output node: id, author, depth, score, text, created_utc, placeholder.
    """
    nodes = {c["id"]: c for c in comments}
    children: dict[str | None, list[str]] = {}
    for c in comments:
        parent = strip_prefix(c["parent_id"]) if c["parent_id"].startswith("t1_") else None
        if parent not in nodes or parent == c["id"]:
            parent = None
        children.setdefault(parent, []).append(c["id"])
    for kids in children.values():
        kids.sort(key=lambda i: (-(nodes[i]["score"] or 0), nodes[i]["created_utc"], i))

    # depth-first order, skipping bot subtrees
    order: list[tuple[str, int]] = []
    stack = [(cid, 0) for cid in reversed(children.get(None, []))]
    seen: set[str] = set()
    while stack:
        cid, depth = stack.pop()
        if cid in seen or nodes[cid]["is_bot"]:
            continue
        seen.add(cid)
        order.append((cid, depth))
        stack.extend((kid, depth + 1) for kid in reversed(children.get(cid, [])))

    text = {cid: ("" if nodes[cid]["is_deleted"]
                  else scrub_mentions(normalise_ws(nodes[cid]["body"])))
            for cid, _ in order}
    # children come after their parent in `order`, so walk it backwards to decide survival
    survives: dict[str, bool] = {}
    has_live_child: dict[str, bool] = {}
    for cid, _ in reversed(order):
        live_child = any(survives.get(kid, False) for kid in children.get(cid, []))
        own = bool(text[cid]) and cid not in duplicate_ids
        has_live_child[cid] = live_child
        survives[cid] = own or live_child

    out = []
    for cid, depth in order:
        if not survives[cid]:
            continue
        node = nodes[cid]
        if text[cid]:
            out.append({"id": cid, "author": node["author_hash"], "depth": depth,
                        "score": node["score"], "text": text[cid],
                        "created_utc": node["created_utc"], "placeholder": False})
        else:
            out.append({"id": cid, "author": None, "depth": depth, "score": None,
                        "text": PLACEHOLDER, "created_utc": node["created_utc"],
                        "placeholder": True})
    return out
