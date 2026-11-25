"""Pass 3: the answer. The model receives the computed sections (with the labels' one-line
claims), the goal and the user's situation, never the raw thread. It writes the answer, groups
outcome reasons, and names the topic, sides and outcome of each argument thread. Every id it
returns is checked; aggregate.py recounts everything it grouped."""

from __future__ import annotations

from pathlib import Path

from ..llm.pricing import ModelInfo, est_tokens
from ..llm.provider import Provider, Usage
from . import aggregate
from .budget import Budget
from .schemas import SynthesisResult

PROMPT = (Path(__file__).parent / "prompts" / "thread_synthesize.md").read_text(encoding="utf-8")
SYSTEM = PROMPT.split("-->", 1)[1].strip()
OUTPUT_TOKENS = 3000
SCHEMA_TOKENS = 1500
REASONS_MAX = 400          # reasons listed for grouping, most upvoted first


def _counts(row: dict, keys) -> str:
    return ", ".join(f"{k} {row[k]}" for k in keys)


def build_input(computed: dict, labels: list[dict], entities: list[dict], goal: dict,
                post: dict, coverage: dict) -> str:
    by_cid = {l["cid"]: l for l in labels}
    lines = [f"GOAL: {goal.get('text') or 'Summarise what the thread says.'}"]
    if goal.get("user_situation"):
        lines.append(f"READER'S SITUATION: {goal['user_situation']}")
    lines += [f'POST: "{post.get("title", "")}" (r/{post.get("subreddit", "")})']
    if post.get("main_claim"):
        lines.append(f"OP ASKS OR CLAIMS: {post['main_claim']}")
    lines.append(f"COVERAGE: {coverage.get('labelled', 0)} comments labelled of "
                 f"{coverage.get('comments_total', 0)}; {computed['noise']} labelled as noise "
                 "and left out of all counts.")
    lines.append("ENTITIES: " + " | ".join(f"{e['eid']} {e['name']}" for e in entities))

    lines.append("\nSTANCES PER ENTITY (counts; top comments by upvotes):")
    for r in computed["stance_by_entity"]:
        lines.append(f"{r['eid']} {r['name']}: {_counts(r, aggregate.POSITIONS)}; "
                     f"{r['personal_experience']} of these are personal experience")
        for side in ("top_for", "top_against"):
            for it in r[side]:
                lines.append(f"  {side[4:]} {it['cid']} ↑{it['score']}: {it['claim']}")

    lines.append("\nOUTCOMES PER ENTITY (people who tried it):")
    for r in computed["outcomes_by_entity"]:
        lines.append(f"{r['eid']} {r['name']}: {_counts(r, aggregate.OUTCOME_TYPES)}")
    lines.append("REASONS TO GROUP (id, entity, outcome: reason):")
    reasons = [(eid, r) for eid, rs in aggregate.outcome_reasons(labels).items() for r in rs]
    reasons.sort(key=lambda x: aggregate.rank_key(by_cid[x[1]["cid"]]))
    for eid, r in reasons[:REASONS_MAX]:
        lines.append(f"  {r['cid']} {eid} {r['outcome']}: {r['reason'] or '(no reason given)'}")

    if computed["condition_matrix"]:
        lines.append("\nCONDITIONS (condition, entity: outcome counts; roles):")
        for r in computed["condition_matrix"][:40]:
            lines.append(f"  {r['condition']}, {r['eid'] or 'no entity'}: "
                         f"{_counts(r, aggregate.OUTCOME_TYPES)}; " + ", ".join(
                             f"{k} {v}" for k, v in r["role_counts"].items()))

    if computed["argument_threads"]:
        lines.append("\nARGUMENT THREADS (name the topic and the sides):")
        for t in computed["argument_threads"]:
            lines.append(f"THREAD root_cid {t['root_cid']}: {t['replies']} replies, "
                         f"{t['disputes']} disputes or corrections, {t['agrees']} agreements")
            root = by_cid.get(t["root_cid"])
            if root:
                lines.append(f"  {root['cid']} ↑{root['score']}: {root['claim']}")
            for l in t.get("_members", []):
                lines.append(f"  {l['cid']} ↑{l['score']} {l['reply_relation']['type']}: "
                             f"{l['claim']}")

    a = computed["analytics"]
    lines.append("\nEVIDENCE TYPES: " + ", ".join(
        f"{k} {v}" for k, v in a["evidence_type_distribution"].items()))
    lines.append("SENTIMENT (-2..2): " + ", ".join(
        f"{k}: {v}" for k, v in a["sentiment_distribution"].items()))
    if a["most_contested"]:
        lines.append("MOST CONTESTED: " + "; ".join(
            f"{r['cid']} ({r['disputes']} disputes, {r['agrees']} agrees, {r['replies']} "
            f"replies): {r['claim']}" for r in a["most_contested"]))
    lines.append("MENTIONS: " + "; ".join(
        f"{m['name']} in {m['comments']} comments, average sentiment {m['avg_sentiment']}"
        for m in a["mentions"][:25]))
    return "\n".join(lines)


def with_members(computed: dict, labels: list[dict], tree: dict) -> dict:
    """Add each argument thread's labelled comments (for the prompt only)."""
    by_cid = {l["cid"]: l for l in aggregate.usable(labels)}
    kids = aggregate.children_of(tree)
    for t in computed["argument_threads"]:
        t["_members"] = [by_cid[c] for c in aggregate.subtree(t["root_cid"], kids)
                         if c in by_cid][:60]
    return computed


def estimate_tokens(text: str) -> tuple[int, int]:
    return est_tokens(SYSTEM + text) + SCHEMA_TOKENS, OUTPUT_TOKENS


def estimate_before_labels(labelled: int, info: ModelInfo) -> dict:
    """A rough figure before the labels exist: about 40 input tokens per labelled comment."""
    tokens_in = 4000 + 40 * labelled
    return {"input_tokens": tokens_in, "output_tokens": OUTPUT_TOKENS,
            "usd": info.cost(tokens_in, OUTPUT_TOKENS)}


def verify(result: SynthesisResult, labels: list[dict], entities: list[dict],
           threads: list[dict]) -> tuple[dict, list[str]]:
    known = {l["cid"] for l in labels}
    eids = {e["eid"] for e in entities}
    roots = {t["root_cid"] for t in threads}
    data = result.model_dump()
    dropped = 0

    def keep(cids):
        nonlocal dropped
        good = [c for c in dict.fromkeys(cids) if c in known]
        dropped += len(set(cids)) - len(good)
        return good

    fits = []
    for fit in data["answer"]["best_fit_for_situation"]:
        if fit["eid"] not in eids:
            dropped += 1
            continue
        fits.append({**fit, "support_cids": keep(fit["support_cids"]),
                     "against_cids": keep(fit["against_cids"])})
    data["answer"]["best_fit_for_situation"] = fits
    dropped += sum(1 for c in data["reason_clusters"] if c["eid"] not in eids)
    dropped += sum(1 for n in data["arguments"] if n["root_cid"] not in roots)
    data["reason_clusters"] = [{**c, "cids": keep(c["cids"])} for c in data["reason_clusters"]
                               if c["eid"] in eids]
    data["arguments"] = [{**n, "sides": [{**s, "cids": keep(s["cids"])} for s in n["sides"]]}
                         for n in data["arguments"] if n["root_cid"] in roots]
    warnings = [f"The answer cited {dropped} comment or entity id(s) that do not exist; they "
                "were removed."] if dropped else []
    data["ids_dropped"] = dropped
    return data, warnings


def run(provider: Provider, text: str, info: ModelInfo, budget: Budget, labels: list[dict],
        entities: list[dict], threads: list[dict]) -> tuple[dict, Usage, list[str]]:
    tokens_in, tokens_out = estimate_tokens(text)
    est = info.cost(tokens_in, tokens_out) or 0.0
    budget.require(est)
    try:
        result, usage = provider.complete_json(SYSTEM, text, SynthesisResult, "synthesize",
                                               max_tokens=8192)
    except Exception as exc:
        budget.settle(est, getattr(exc, "usage", Usage()))
        raise
    budget.settle(est, usage)
    data, warnings = verify(result, labels, entities, threads)
    return data, usage, warnings
