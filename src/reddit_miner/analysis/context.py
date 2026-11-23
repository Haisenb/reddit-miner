"""ThreadContext: what the models see. Short ids (p0 for the post, c1..cN for comments in
tree order), the compact text format, the post block (with image descriptions), the
low-value skip, the scan sample and the token-sized label batches."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

from ..fetch_thread import load_tree, summary
from ..llm.pricing import est_tokens

POST_MAX_TOKENS = 2000          # the post block in every label batch
DEFAULT_CONTEXT = 32000         # when a model's context length is unknown
LABEL_CONTEXT_SHARE = 0.5       # a label batch fills at most half the label model's context
SCAN_CONTEXT_SHARE = 0.4        # the scan sample: at most 40% of the scan model's context
SCAN_MAX_TOKENS = 50000         # ... and never more than this, to keep the scan cheap
MAX_BATCH_COMMENTS = 150        # the spec's ceiling ...
OUTPUT_TOKENS_PER_LABEL = 130   # ... but a batch's labels must fit a common 8k output limit:
LABEL_MAX_OUTPUT = 8192
MAX_LABELS_PER_BATCH = min(MAX_BATCH_COMMENTS, int(LABEL_MAX_OUTPUT * 0.8 / OUTPUT_TOKENS_PER_LABEL))
PROMPT_OVERHEAD = 3000          # system prompt + schema, in tokens
LOW_VALUE_WORDS = 6


@dataclass
class Node:
    cid: str
    reddit_id: str
    parent: str | None          # parent cid
    depth: int
    author: str | None
    is_op: bool
    score: int | None
    reply_count: int
    text: str
    placeholder: bool

    @property
    def words(self) -> int:
        return len(self.text.split())


@dataclass
class Batch:
    index: int
    of: int
    label_cids: list[str]
    context_only_cids: list[str]


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


@dataclass
class ThreadContext:
    post: dict
    nodes: list[Node]
    images: list[dict] = field(default_factory=list)     # position, caption, description
    entities: list[dict] = field(default_factory=list)   # eid, name, type, aliases

    def __post_init__(self):
        self.by_cid = {n.cid: n for n in self.nodes}
        self.by_reddit = {n.reddit_id: n for n in self.nodes}

    @classmethod
    def load(cls, conn: sqlite3.Connection, post_id: str) -> "ThreadContext":
        info = summary(conn, post_id)
        if info is None:
            raise ValueError("That post has not been downloaded yet.")
        tree = load_tree(conn, post_id)
        ids = {c["id"]: f"c{i}" for i, c in enumerate(tree, 1)}
        nodes = [Node(cid=ids[c["id"]], reddit_id=c["id"],
                      parent=ids.get(c["parent"]) if c["parent"] else None, depth=c["depth"],
                      author=c["author"], is_op=c["is_op"], score=c["score"],
                      reply_count=c["reply_count"], text=c["text"] if not c["placeholder"] else "",
                      placeholder=c["placeholder"]) for c in tree]
        p = info["post"]
        post = {"pid": "p0", "reddit_id": p["id"], "subreddit": p["subreddit"],
                "title": p["title"], "body": "" if p["body"] == "[deleted]" else p["body"],
                "body_deleted": p["body"] == "[deleted]", "flair": p["flair"],
                "score": p["score"], "num_comments": p["num_comments"],
                "created_utc": p["created_utc"], "url": p["url"]}
        return cls(post=post, nodes=nodes)

    # ---- text --------------------------------------------------------------------------------

    def image_lines(self) -> list[str]:
        lines = []
        for image in self.images:
            d = image["description"]
            caption = f' (caption: "{image["caption"]}")' if image.get("caption") else ""
            lines.append(f"IMAGE {image['position']}{caption} (from the vision model): "
                         f"{_one_line(d.get('shows', ''))}")
            if d.get("text_transcribed"):
                lines.append("  Text in the image: " + " / ".join(
                    _one_line(t) for t in d["text_transcribed"].splitlines() if t.strip()))
            items = []
            for item in d.get("items") or []:
                extra = ", ".join(f"{k} {item[k]}" for k in ("tier", "dose", "price", "note")
                                  if item.get(k))
                items.append(item["name"] + (f" ({extra})" if extra else ""))
            if items:
                lines.append("  Items: " + "; ".join(items))
            if d.get("uncertain"):
                lines.append(f"  Could not read: {_one_line(d['uncertain'])}")
        return lines

    def post_block(self, max_tokens: int | None = None) -> str:
        """Header, image descriptions, then the body; truncated from the end (the body goes
        first) when max_tokens is given."""
        p = self.post
        head = f'POST p0 ↑{p["score"]} | r/{p["subreddit"]} | "{_one_line(p["title"])}"'
        if p.get("flair"):
            head += f" | flair: {p['flair']}"
        body = ("(the post text was removed or deleted)" if p["body_deleted"]
                else p["body"] or "(no text)")
        text = "\n".join([head, *self.image_lines(), body])
        if max_tokens and est_tokens(text) > max_tokens:
            text = text[:max_tokens * 4].rstrip() + " [...post truncated]"
        return text

    def entities_line(self) -> str:
        if not self.entities:
            return "ENTITIES: (none yet)"
        parts = []
        for e in self.entities:
            alias = f" ({', '.join(e['aliases'])})" if e.get("aliases") else ""
            parts.append(f"{e['eid']} {e['name']}{alias}")
        return "ENTITIES: " + " | ".join(parts)

    def comment_line(self, node: Node) -> str:
        indent = "  " * node.depth
        if node.placeholder:
            return f"{indent}[{node.cid} deleted parent]"
        meta = [node.cid, f"↑{node.score}", node.author or "u_unknown"]
        if node.is_op:
            meta.append("OP")
        if node.parent:
            meta.append(f"←{node.parent}")
        return f"{indent}[{' '.join(meta)}] {_one_line(node.text)}"

    def render(self, cids: set[str]) -> str:
        return "\n".join(self.comment_line(n) for n in self.nodes if n.cid in cids)

    # ---- choosing what to label ----------------------------------------------------------------

    @staticmethod
    def low_value(node: Node) -> bool:
        return (node.words < LOW_VALUE_WORDS and node.reply_count == 0
                and (node.score or 0) <= 1)

    def targets(self, skip_low_value: bool) -> tuple[list[Node], list[Node]]:
        """(to label, skipped as low value). Placeholders are never labelled."""
        label, skipped = [], []
        for n in self.nodes:
            if n.placeholder:
                continue
            (skipped if skip_low_value and self.low_value(n) else label).append(n)
        return label, skipped

    def ancestors(self, node: Node) -> list[Node]:
        chain, parent = [], node.parent
        while parent and parent in self.by_cid:
            chain.append(self.by_cid[parent])
            parent = self.by_cid[parent].parent
        return chain

    def batches(self, targets: list[Node], context_length: int | None,
                max_labels: int | None = None) -> list[Batch]:
        """Token-sized batches in tree order (so siblings and subtrees stay together), each
        with the parent chain of its comments as context-only lines."""
        budget = int((context_length or DEFAULT_CONTEXT) * LABEL_CONTEXT_SHARE) \
            - est_tokens(self.post_block(POST_MAX_TOKENS)) - est_tokens(self.entities_line()) \
            - PROMPT_OVERHEAD
        budget = max(budget, 1000)
        max_labels = max_labels or MAX_LABELS_PER_BATCH
        groups: list[tuple[list[str], list[str]]] = []
        labels: list[str] = []
        context: list[str] = []
        used = 0

        def chain_cost(node: Node, have: set[str]) -> tuple[list[str], int]:
            extra = [a.cid for a in self.ancestors(node) if a.cid not in have]
            return extra, sum(est_tokens(self.comment_line(self.by_cid[c])) for c in extra)

        for node in targets:
            own = est_tokens(self.comment_line(node))
            extra, cost = chain_cost(node, set(labels) | set(context))
            full = labels and (len(labels) >= max_labels or used + own + cost > budget
                               or (node.depth == 0 and used > 0.7 * budget))
            if full:
                groups.append((labels, context))
                labels, context, used = [], [], 0
                extra, cost = chain_cost(node, set())
            labels.append(node.cid)
            context.extend(c for c in extra if c not in context)
            used += own + cost
        if labels:
            groups.append((labels, context))
        order = {n.cid: i for i, n in enumerate(self.nodes)}
        return [Batch(i, len(groups), lab, sorted((c for c in ctx if c not in lab),
                                                  key=order.get))
                for i, (lab, ctx) in enumerate(groups, 1)]

    def batch_text(self, batch: Batch) -> str:
        shown = set(batch.label_cids) | set(batch.context_only_cids)
        footer = (f"(context only: {', '.join(batch.context_only_cids) or 'none'})  "
                  f"LABEL THESE: {', '.join(batch.label_cids)}")
        return "\n\n".join([self.post_block(POST_MAX_TOKENS), self.entities_line(),
                            f"COMMENTS (batch {batch.index} of {batch.of})",
                            self.render(shown), footer])

    def scan_sample(self, context_length: int | None) -> list[Node]:
        """The top comments by score that fit the scan budget."""
        budget = min(int((context_length or DEFAULT_CONTEXT) * SCAN_CONTEXT_SHARE),
                     SCAN_MAX_TOKENS) - est_tokens(self.post_block()) - PROMPT_OVERHEAD
        chosen, used = [], 0
        for n in sorted((n for n in self.nodes if not n.placeholder),
                        key=lambda n: (-(n.score or 0), -n.reply_count, n.cid)):
            cost = est_tokens(self.comment_line(n))
            if used + cost > budget:
                continue
            chosen.append(n)
            used += cost
        return chosen

    def scan_text(self, sample: list[Node]) -> str:
        cids = {n.cid for n in sample}
        total = sum(1 for n in self.nodes if not n.placeholder)
        return "\n\n".join([self.post_block(),
                            f"COMMENTS: the {len(sample)} most upvoted of {total}, in thread "
                            "order", self.render(cids)])
