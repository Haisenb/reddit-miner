"""Pass 2: one label per comment, in parallel batches.

1. Labels already in the cache for (comment, schema version, label model), with an unchanged
   comment text, are reused: no model call.
2. The rest go out in token-sized batches, `parallel` at a time. Before each batch its
   estimated cost is reserved against the budget; when the cap would be passed no new batch
   starts, running ones finish and their labels are kept, and BudgetReached is raised.
3. Each answer is verified (ids, quotes, entities) and every good label is cached at once, so
   a pause, a crash or a second analysis loses nothing.
4. Ids the model left out are retried once, in a smaller batch of their own.
5. A batch that still fails (bad output, rate limit, server) is counted and the run goes on.
   Errors that would fail every batch (key, credit, model, settings) stop the run.
The database is only touched from the calling thread; worker threads only call the model.
"""

from __future__ import annotations

import json
import sqlite3
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..db import now_ts
from ..fetch import FetchInterrupted
from ..llm.pricing import ModelInfo, est_tokens
from ..llm.provider import LLMError, Provider, Usage
from .budget import Budget, BudgetReached
from .context import OUTPUT_TOKENS_PER_LABEL, Batch, ThreadContext
from .schemas import SCHEMA_VERSION, LabelBatch
from .verify import Entities, check_labels, from_cache, text_hash, to_cache

PROMPT = (Path(__file__).parent / "prompts" / "thread_label.md").read_text(encoding="utf-8")
SYSTEM = PROMPT.split("-->", 1)[1].strip()
SCHEMA_TOKENS = 1500
FATAL = ("config", "auth", "credits", "model")


@dataclass
class LabelRun:
    labels: dict[str, dict] = field(default_factory=dict)      # cid -> label
    usage: Usage = field(default_factory=Usage)
    coverage: dict = field(default_factory=dict)


def batch_estimate(ctx: ThreadContext, batch: Batch, info: ModelInfo) -> tuple[int, int, float]:
    tokens_in = est_tokens(SYSTEM + ctx.batch_text(batch)) + SCHEMA_TOKENS
    tokens_out = len(batch.label_cids) * OUTPUT_TOKENS_PER_LABEL + 200
    return tokens_in, tokens_out, info.cost(tokens_in, tokens_out) or 0.0


def max_tokens_for(batch: Batch) -> int:
    return min(8192, len(batch.label_cids) * OUTPUT_TOKENS_PER_LABEL * 2 + 512)


def cached_labels(conn: sqlite3.Connection, ctx: ThreadContext, targets, model: str,
                  entities: Entities) -> dict[str, dict]:
    found: dict[str, dict] = {}
    cid_of = {n.reddit_id: n.cid for n in ctx.nodes}
    for node in targets:
        row = conn.execute("SELECT label FROM analysis_labels WHERE comment_id=? AND "
                           "schema_version=? AND model=?",
                           (node.reddit_id, SCHEMA_VERSION, model)).fetchone()
        if row is None:
            continue
        data = json.loads(row["label"])
        if data.get("text_hash") != text_hash(node.text):
            continue                    # the comment was edited since: label it again
        found[node.cid] = from_cache(data, node.cid, cid_of, entities)
    return found


def plan(ctx: ThreadContext, model: str, info: ModelInfo, skip_low_value: bool,
         conn: sqlite3.Connection, entities: Entities) -> dict:
    """What a label run would do right now (also used for the estimate shown before it)."""
    targets, skipped = ctx.targets(skip_low_value)
    have = cached_labels(conn, ctx, targets, model, entities)
    todo = [n for n in targets if n.cid not in have]
    batches = ctx.batches(todo, info.context_length)
    tokens_in = tokens_out = 0
    usd = 0.0
    for b in batches:
        i, o, cost = batch_estimate(ctx, b, info)
        tokens_in, tokens_out, usd = tokens_in + i, tokens_out + o, usd + cost
    return {"targets": targets, "skipped": skipped, "cached": have, "todo": todo,
            "batches": batches, "input_tokens": tokens_in, "output_tokens": tokens_out,
            "usd": usd if info.priced else None}


def run(conn: sqlite3.Connection, provider: Provider, ctx: ThreadContext, entities: Entities,
        info: ModelInfo, *, skip_low_value: bool, parallel: int, budget: Budget,
        progress: Callable[[dict], None] = lambda p: None,
        should_stop: Callable[[], bool] = lambda: False,
        log: Callable[[str], None] = lambda s: None) -> LabelRun:
    model = provider.model_for("label")
    p = plan(ctx, model, info, skip_low_value, conn, entities)
    out = LabelRun(labels=dict(p["cached"]))
    reddit_of = {n.cid: n.reddit_id for n in ctx.nodes}
    texts = {n.cid: n.text for n in ctx.nodes}
    known = set(ctx.by_cid)
    counts = {"dropped_bad_id": 0, "quotes_nulled": 0, "duplicates": 0, "failed_batches": 0,
              "failed_comments": 0, "retried": 0, "missing": 0}
    queue: list[tuple[Batch, bool]] = [(b, False) for b in p["batches"]]   # (batch, is_retry)
    total = len(queue)
    done = 0
    stop_reason: str | None = None
    budget_error: BudgetReached | None = None
    fatal: LLMError | None = None
    log(f"Labels: {len(p['targets']):,} comments to label, {len(p['cached']):,} from the cache, "
        f"{len(p['skipped']):,} skipped as low value, {len(p['todo']):,} in {total} batch(es).")

    def report() -> None:
        progress({"batches_done": done, "batches_total": total, "labels": len(out.labels),
                  "to_label": len(p["targets"]), "cached": len(p["cached"]),
                  "usd": round(budget.spent, 6), "budget": budget.cap})

    def call(batch: Batch) -> tuple:
        try:
            result, usage = provider.complete_json(SYSTEM, ctx.batch_text(batch), LabelBatch,
                                                   "label", max_tokens=max_tokens_for(batch))
            return [l.model_dump() for l in result.labels], usage, None
        except LLMError as exc:
            return None, exc.usage, exc

    def store(labels: dict[str, dict]) -> None:
        for cid, label in labels.items():
            conn.execute("INSERT OR REPLACE INTO analysis_labels (comment_id, schema_version, "
                         "model, label, created) VALUES (?,?,?,?,?)",
                         (reddit_of[cid], SCHEMA_VERSION, model,
                          json.dumps(to_cache(label, reddit_of, entities, texts[cid]),
                                     ensure_ascii=False), now_ts()))
        conn.commit()

    report()
    running: dict[Future, tuple[Batch, bool, float]] = {}
    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        while queue or running:
            while queue and len(running) < max(1, parallel) and stop_reason is None:
                if should_stop():
                    stop_reason = "stop"
                    break
                batch, retry = queue[0]
                est = batch_estimate(ctx, batch, info)[2]
                if not budget.reserve(est):
                    stop_reason = "budget"
                    budget_error = BudgetReached(budget.spent, budget.cap, est)
                    break
                queue.pop(0)
                running[pool.submit(call, batch)] = (batch, retry, est)
            if not running:
                break
            finished, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in finished:
                batch, retry, est = running.pop(future)
                raw, usage, error = future.result()
                budget.settle(est, usage)
                out.usage = out.usage + usage
                done += 1
                if error is not None:
                    if error.kind in FATAL:
                        fatal = fatal or error
                        stop_reason = stop_reason or "fatal"
                        continue
                    counts["failed_batches"] += 1
                    counts["failed_comments"] += len(batch.label_cids)
                    log(f"  batch {batch.index}{' (retry)' if retry else ''} failed: "
                        f"{error.message}")
                    continue
                wanted = set(batch.label_cids)
                checked = check_labels(raw, wanted, texts, known, entities)
                for key in ("dropped_bad_id", "quotes_nulled", "duplicates"):
                    counts[key] += getattr(checked, key)
                store(checked.labels)
                out.labels.update(checked.labels)
                missing = [c for c in batch.label_cids if c not in checked.labels]
                if missing and not retry:
                    nodes = [ctx.by_cid[c] for c in missing]
                    smaller = max(1, len(missing) // 2) if len(missing) > 1 else 1
                    extra = ctx.batches(nodes, info.context_length, max_labels=smaller)
                    queue.extend((b, True) for b in extra)
                    total += len(extra)
                    counts["retried"] += len(missing)
                elif missing:
                    counts["missing"] += len(missing)
                log(f"  batch {batch.index}{' (retry)' if retry else ''}: "
                    f"{len(checked.labels)} labels"
                    + (f", {checked.quotes_nulled} quote(s) not found in the comment"
                       if checked.quotes_nulled else "")
                    + (f", {checked.dropped_bad_id} unknown id(s) dropped"
                       if checked.dropped_bad_id else "")
                    + (f", {len(missing)} missing" if missing else ""))
                report()
            if stop_reason is None and should_stop():
                stop_reason = "stop"

    out.coverage = {
        "comments_total": sum(1 for n in ctx.nodes if not n.placeholder),
        "to_label": len(p["targets"]), "labelled": len(out.labels),
        "from_cache": len(p["cached"]), "skipped_low_value": len(p["skipped"]),
        "labels_dropped_bad_id": counts["dropped_bad_id"],
        "quotes_nulled": counts["quotes_nulled"], "duplicate_labels": counts["duplicates"],
        "retried_missing": counts["retried"], "still_missing": counts["missing"],
        "failed_batches": counts["failed_batches"],
        "unlabelled": len(p["targets"]) - len(out.labels),
    }
    report()
    # a run that stops early still reports what it spent and labelled (exc.run)
    if fatal is not None:
        fatal.usage = out.usage
        fatal.run = out
        raise fatal
    if stop_reason == "budget":
        # rebuilt now that the batches that were running have settled, so "spent" is right
        budget_error = BudgetReached(budget.spent, budget.cap, budget_error.needed)
        budget_error.run = out
        raise budget_error
    if stop_reason == "stop":
        stopped = FetchInterrupted()
        stopped.run = out
        raise stopped
    return out
