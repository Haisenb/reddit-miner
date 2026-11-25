"""Analyses in the database, and the two jobs that run them.

    create()       -> status scanning; the models, prices and settings are fixed here
    run_scan()     -> vision (if the post has images) + scan -> status awaiting_input
    set_goal()     -> the user's option or own goal, and situation -> status labelling
    run_analyze()  -> labels -> aggregate -> synthesize -> report -> status done
    change_goal()  -> a new analysis that reuses the scan and every label: only the answer
                      is paid for

Costs are added up per step in `analyses.cost`. A budget stop leaves status paused_budget;
set_budget() raises the cap and the job is resumed.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Callable

from ..db import now_ts
from ..fetch import FetchInterrupted
from ..llm import keys
from ..llm import settings as ai_settings
from ..llm.openai_compat import OpenAICompatibleProvider
from ..llm.presets import SLOTS, label as provider_label
from ..llm.pricing import ModelInfo
from ..llm.provider import Provider, Usage
from ..config import load_config
from ..fetch_thread import summary
from . import aggregate
from . import label as label_pass
from . import report as report_mod
from . import scan as scan_pass
from . import synthesize as synth_pass
from . import vision
from .budget import Budget, BudgetReached
from .context import ThreadContext
from .schemas import SCHEMA_VERSION
from .verify import Entities

STEPS = ("vision", "scan", "label", "synthesize")


class AnalysisError(Exception):
    """Plain-language reason an analysis cannot start or continue."""

    def __init__(self, message: str, details: str | None = None):
        super().__init__(message)
        self.message, self.details = message, details


def make_provider(home: Path, models: dict) -> Provider:
    """The provider for an analysis: the current key and base URL, the analysis's own models.
    Tests replace this function."""
    pid = models["provider"]
    provider = OpenAICompatibleProvider.from_settings(home, pid)
    provider.slots = {slot: models.get(slot) for slot in SLOTS}
    settings = ai_settings.load(home)
    for model in {m for m in provider.slots.values() if m}:
        provider.models[model] = info_of(models, model)
        provider.json_modes.setdefault(model, ai_settings.json_mode_for(home, settings, model,
                                                                         pid))
    return provider


def info_of(models: dict, model: str | None) -> ModelInfo:
    raw = (models.get("info") or {}).get(model or "") or {}
    known = {k: raw.get(k) for k in ("context_length", "input_per_m", "output_per_m", "vision")}
    return ModelInfo(id=model or "", **known)


# ---- rows ------------------------------------------------------------------------------------

JSON_FIELDS = ("goal", "models", "cost", "scan", "entities", "settings", "coverage", "warnings")


def get(conn: sqlite3.Connection, analysis_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM analyses WHERE id=?", (analysis_id,)).fetchone()
    if row is None:
        return None
    out = dict(row)
    for key in JSON_FIELDS:
        out[key] = json.loads(out[key]) if out[key] else None
    out["warnings"] = out["warnings"] or []
    return out


def list_for_post(conn: sqlite3.Connection, post_id: str) -> list[dict]:
    return [get(conn, r["id"]) for r in conn.execute(
        "SELECT id FROM analyses WHERE post_id=? ORDER BY id DESC", (post_id,))]


def _update(conn: sqlite3.Connection, analysis_id: int, **fields) -> None:
    for key in JSON_FIELDS:
        if key in fields and not isinstance(fields[key], str) and fields[key] is not None:
            fields[key] = json.dumps(fields[key], ensure_ascii=False)
    fields["updated"] = now_ts()
    sets = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE analyses SET {sets} WHERE id=?", (*fields.values(), analysis_id))
    conn.commit()


def empty_cost() -> dict:
    return {"input_tokens": 0, "output_tokens": 0, "usd": 0.0, "estimated": False, "calls": 0,
            "by_step": {s: 0.0 for s in STEPS}}


def add_cost(conn: sqlite3.Connection, analysis_id: int, step: str, usage: Usage) -> dict:
    cost = get(conn, analysis_id)["cost"]
    cost["input_tokens"] += usage.input_tokens
    cost["output_tokens"] += usage.output_tokens
    cost["calls"] += usage.calls
    cost["estimated"] = cost["estimated"] or usage.estimated
    usd = usage.usd or 0.0
    cost["usd"] = round(cost["usd"] + usd, 8)
    cost["by_step"][step] = round(cost["by_step"].get(step, 0.0) + usd, 8)
    _update(conn, analysis_id, cost=cost)
    return cost


def add_warnings(conn: sqlite3.Connection, analysis_id: int, new: list[str]) -> None:
    if new:
        current = get(conn, analysis_id)["warnings"]
        _update(conn, analysis_id, warnings=current + [w for w in new if w not in current])


# ---- checks before anything is sent ----------------------------------------------------------

def models_now(home: Path, model: str | None = None) -> dict:
    """The models, prices and context lengths an analysis started now would use. `model`
    replaces the scan, label and synthesize models (the vision model stays)."""
    s = ai_settings.load(home)
    models = {"provider": s.provider, "provider_label": provider_label(s.provider)}
    for slot in SLOTS:
        models[slot] = s.model_for(slot)
    if model:
        for slot in ("scan", "label", "synthesize"):
            models[slot] = model
    models["info"] = {m: ai_settings.model_info(home, s, m).view()
                      for m in {models[slot] for slot in SLOTS if models[slot]}}
    return models


def readiness(conn: sqlite3.Connection, home: Path, post_id: str, models: dict) -> list[str]:
    """Raise AnalysisError when the analysis cannot run; return warnings when it can."""
    if conn.execute("SELECT 1 FROM posts WHERE id=?", (post_id,)).fetchone() is None:
        raise AnalysisError("Download the post first (step 1).")
    label = models["provider_label"]
    if models["provider"] != "custom":
        try:
            if not keys.get_key(models["provider"]):
                raise AnalysisError(f"No API key is saved for {label}. Add it in Settings, "
                                    "AI provider.")
        except keys.KeyStoreError as exc:
            raise AnalysisError(str(exc)) from None
    if not models.get("scan"):
        raise AnalysisError(f"Choose a model for {label} in Settings, AI provider.")
    images = vision.post_images(conn, home, post_id)
    used = [models["scan"], models["label"], models["synthesize"]]
    warnings = []
    if images and models.get("vision"):
        used.append(models["vision"])
    elif images:
        warnings.append(f"This post has {len(images)} image(s). No vision model is set, so the "
                        "image content will be ignored. Choose one in Settings, AI provider.")
    unpriced = sorted({m for m in used if not info_of(models, m).priced})
    if unpriced:
        raise AnalysisError("Enter the prices of " + ", ".join(unpriced) + " in Settings, AI "
                            "provider, so the cost can be estimated and the budget cap works "
                            "(use 0 for a free or local model).")
    return warnings


# ---- scan ------------------------------------------------------------------------------------

def scan_estimate(conn: sqlite3.Connection, home: Path, post_id: str,
                  situation: str | None = None) -> dict:
    models = models_now(home)
    problem = None
    try:
        warnings = readiness(conn, home, post_id, models)
    except AnalysisError as exc:
        problem, warnings = exc.message, []
    out = {"models": models, "problem": problem, "warnings": warnings, "vision": None,
           "scan": None, "usd": None, "budget": ai_settings.load(home).budget_usd}
    if conn.execute("SELECT 1 FROM posts WHERE id=?", (post_id,)).fetchone() is None:
        return out
    ctx = ThreadContext.load(conn, post_id)
    total = 0.0
    if models.get("vision"):
        images = vision.post_images(conn, home, post_id)
        have = vision.cached(conn, images, models["vision"])
        todo = [i for i in images if i["position"] not in have]
        if images:
            est = vision.estimate(todo, info_of(models, models["vision"])) if todo else \
                {"images": 0, "input_tokens": 0, "output_tokens": 0, "usd": 0.0}
            est["cached"] = len(have)
            out["vision"] = est
            total += est["usd"] or 0.0
            vision.load_cached_into(conn, home, ctx, models["vision"])
    if models.get("scan"):
        est = scan_pass.estimate(ctx, info_of(models, models["scan"]), situation)
        out["scan"] = est
        total += est["usd"] or 0.0
        out["usd"] = round(total, 6) if not problem else None
    return out


def create(conn: sqlite3.Connection, home: Path, post_id: str, *, budget: float | None = None,
           situation: str | None = None, model: str | None = None) -> dict:
    models = models_now(home, model)
    warnings = readiness(conn, home, post_id, models)
    s = ai_settings.load(home)
    cap = float(budget) if budget is not None else s.budget_usd
    if not 0 < cap <= 100:
        raise AnalysisError("The budget cap must be more than $0 and at most $100.")
    goal = {"option_id": None, "text": None, "user_situation": (situation or "").strip() or None}
    now = now_ts()
    cur = conn.execute(
        "INSERT INTO analyses (post_id, created, goal, models, status, budget, cost, settings, "
        "warnings, updated) VALUES (?,?,?,?, 'scanning', ?,?,?,?,?)",
        (post_id, now, json.dumps(goal), json.dumps(models), cap, json.dumps(empty_cost()),
         json.dumps({"skip_low_value": s.skip_low_value, "parallel_batches": s.parallel_batches,
                     "schema_version": SCHEMA_VERSION}),
         json.dumps(warnings), now))
    conn.commit()
    return get(conn, cur.lastrowid)


def _budget(a: dict) -> Budget:
    return Budget(a["budget"], a["cost"]["usd"])


def run_scan(conn: sqlite3.Connection, home: Path, analysis_id: int, *,
             log: Callable[[str], None] = lambda s: None,
             progress: Callable[[dict], None] = lambda p: None,
             should_stop: Callable[[], bool] = lambda: False) -> dict:
    a = get(conn, analysis_id)
    models = a["models"]
    provider = make_provider(home, models)
    ctx = ThreadContext.load(conn, a["post_id"])
    budget = _budget(a)
    _update(conn, analysis_id, status="scanning")
    try:
        if models.get("vision") and vision.post_images(conn, home, a["post_id"]):
            progress({"step": "vision", "percent": 10.0, "usd": budget.spent,
                      "budget": budget.cap})
            log("Describing the post's image(s) with the vision model")
            _, usage, warnings = vision.describe(conn, home, provider, ctx,
                                                 info_of(models, models["vision"]), budget)
            add_cost(conn, analysis_id, "vision", usage)
            add_warnings(conn, analysis_id, warnings)
            for w in warnings:
                log(f"Warning: {w}")
            log(f"  {len(ctx.images)} image description(s) ready")
        if should_stop():
            raise FetchInterrupted()
        progress({"step": "scan", "percent": 40.0, "usd": budget.spent, "budget": budget.cap})
        log("Scanning the thread")
        try:
            result, usage, warnings = scan_pass.run(provider, ctx, info_of(models, models["scan"]),
                                                    budget, a["goal"].get("user_situation"))
        except Exception as exc:
            add_cost(conn, analysis_id, "scan", getattr(exc, "usage", Usage()))
            raise
        add_cost(conn, analysis_id, "scan", usage)
        add_warnings(conn, analysis_id, warnings)
        result["images_described"] = len(ctx.images)
        _update(conn, analysis_id, scan=result, entities=result["entities"],
                status="awaiting_input")
        log(f"Scan done: {len(result['options'])} options, {len(result['entities'])} entities")
        progress({"step": "awaiting_input", "percent": 100.0, "usd": budget.spent,
                  "budget": budget.cap})
        return get(conn, analysis_id)
    except BudgetReached:
        _update(conn, analysis_id, status="paused_budget")
        raise
    finally:
        if hasattr(provider, "close"):
            provider.close()


def set_goal(conn: sqlite3.Connection, analysis_id: int, *, option_id: str | None = None,
             text: str | None = None, situation: str | None = None,
             skip_low_value: bool | None = None) -> dict:
    a = get(conn, analysis_id)
    if a is None:
        raise AnalysisError("That analysis does not exist.")
    if a["status"] not in ("awaiting_input", "labelled", "done", "failed", "paused_budget",
                           "cancelled"):
        raise AnalysisError("Wait for the scan to finish first.")
    options = {o["id"]: o for o in (a["scan"] or {}).get("options", [])}
    goal_text = (text or "").strip() or None
    if goal_text is None:
        option_id = (option_id or (a["scan"] or {}).get("default_option") or "").lower()
        if option_id not in options:
            raise AnalysisError("Choose one of the scan's options, or write your own goal.")
        option = options[option_id]
        goal_text = f"{option['title']}. {option['why']}"
    else:
        option_id = None
    goal = {"option_id": option_id, "text": goal_text,
            "user_situation": (situation if situation is not None
                               else a["goal"].get("user_situation")) or None}
    settings = a["settings"]
    if skip_low_value is not None:
        settings["skip_low_value"] = bool(skip_low_value)
    _update(conn, analysis_id, goal=goal, settings=settings, status="labelling")
    return get(conn, analysis_id)


def set_budget(conn: sqlite3.Connection, analysis_id: int, cap: float) -> dict:
    a = get(conn, analysis_id)
    if a is None:
        raise AnalysisError("That analysis does not exist.")
    if not 0 < cap <= 100:
        raise AnalysisError("The budget cap must be more than $0 and at most $100.")
    if cap <= a["cost"]["usd"]:
        raise AnalysisError(f"This analysis has already spent ${a['cost']['usd']:.4f}; the new "
                            "cap must be higher than that.")
    _update(conn, analysis_id, budget=round(float(cap), 4))
    return get(conn, analysis_id)


# ---- labels ----------------------------------------------------------------------------------

def _context(conn: sqlite3.Connection, home: Path, a: dict) -> tuple[ThreadContext, Entities]:
    ctx = ThreadContext.load(conn, a["post_id"])
    vision.load_cached_into(conn, home, ctx, a["models"].get("vision"))
    entities = Entities(a["entities"] or [])
    ctx.entities = entities.items
    return ctx, entities


def label_estimate(conn: sqlite3.Connection, home: Path, analysis_id: int,
                   skip_low_value: bool | None = None) -> dict:
    a = get(conn, analysis_id)
    if a is None:
        raise AnalysisError("That analysis does not exist.")
    ctx, entities = _context(conn, home, a)
    model = a["models"]["label"]
    skip = a["settings"]["skip_low_value"] if skip_low_value is None else skip_low_value
    p = label_pass.plan(ctx, model, info_of(a["models"], model), skip, conn, entities)
    synth = synth_pass.estimate_before_labels(len(p["targets"]),
                                              info_of(a["models"], a["models"]["synthesize"]))
    total = None if p["usd"] is None or synth["usd"] is None else round(p["usd"] + synth["usd"],
                                                                         6)
    return {"model": model, "to_label": len(p["targets"]), "cached": len(p["cached"]),
            "skipped_low_value": len(p["skipped"]), "new": len(p["todo"]),
            "batches": len(p["batches"]), "input_tokens": p["input_tokens"],
            "output_tokens": p["output_tokens"], "usd": p["usd"],
            "synthesize": synth, "total_usd": total,
            "spent": a["cost"]["usd"], "budget": a["budget"],
            "skip_low_value": skip}


def run_analyze(conn: sqlite3.Connection, home: Path, analysis_id: int, *,
                log: Callable[[str], None] = lambda s: None,
                progress: Callable[[dict], None] = lambda p: None,
                should_stop: Callable[[], bool] = lambda: False) -> dict:
    a = get(conn, analysis_id)
    if not (a["goal"] or {}).get("text"):
        raise AnalysisError("Choose a goal first.")
    models = a["models"]
    provider = make_provider(home, models)
    ctx, entities = _context(conn, home, a)
    budget = _budget(a)
    _update(conn, analysis_id, status="labelling")

    def on_progress(p: dict) -> None:
        total = p["batches_total"] or 1
        progress({"step": "label", "percent": round(100 * p["batches_done"] / total, 1)
                  if p["batches_total"] else 100.0, **p})

    try:
        result = label_pass.run(conn, provider, ctx, entities, info_of(models, models["label"]),
                                skip_low_value=a["settings"]["skip_low_value"],
                                parallel=a["settings"]["parallel_batches"], budget=budget,
                                progress=on_progress, should_stop=should_stop, log=log)
    except Exception as exc:
        run = getattr(exc, "run", None)
        if run is not None:
            add_cost(conn, analysis_id, "label", run.usage)
            _update(conn, analysis_id, entities=entities.items, coverage=run.coverage)
        status = {BudgetReached: "paused_budget"}.get(type(exc))
        if status:
            _update(conn, analysis_id, status=status)
        raise
    finally:
        if hasattr(provider, "close"):
            provider.close()
    add_cost(conn, analysis_id, "label", result.usage)
    _update(conn, analysis_id, entities=entities.items, coverage=result.coverage,
            status="labelled")
    c = result.coverage
    log(f"Labelled {c['labelled']:,} of {c['to_label']:,} comments ({c['from_cache']:,} from "
        f"the cache); skipped {c['skipped_low_value']:,} as low value; "
        f"{c['quotes_nulled']} quote(s) nulled, {c['labels_dropped_bad_id']} label(s) with an "
        "unknown id dropped.")
    return write_report(conn, home, analysis_id, log=log, progress=progress)


def write_report(conn: sqlite3.Connection, home: Path, analysis_id: int, *,
                 log: Callable[[str], None] = lambda s: None,
                 progress: Callable[[dict], None] = lambda p: None) -> dict:
    """Aggregate, synthesize (one model call), build and export the report."""
    a = get(conn, analysis_id)
    models = a["models"]
    ctx, entities = _context(conn, home, a)
    rows = labels(conn, home, analysis_id)
    tree = {n.cid: n.parent for n in ctx.nodes}
    computed = synth_pass.with_members(aggregate.build(rows, tree, entities.items), rows,
                                       tree)
    post = {**ctx.post, "main_claim": (a["scan"] or {}).get("post_main_claim")}
    text = synth_pass.build_input(computed, rows, entities.items, a["goal"], post,
                                  a["coverage"] or {})
    budget = _budget(a)
    progress({"step": "synthesize", "percent": 100.0, "usd": budget.spent,
              "budget": budget.cap})
    log("Writing the answer")
    provider = make_provider(home, models)
    _update(conn, analysis_id, status="synthesizing")
    try:
        synthesis, usage, warnings = synth_pass.run(
            provider, text, info_of(models, models["synthesize"]), budget, rows, entities.items,
            computed["argument_threads"])
    except BudgetReached:
        _update(conn, analysis_id, status="paused_budget")
        raise
    except Exception as exc:
        add_cost(conn, analysis_id, "synthesize", getattr(exc, "usage", Usage()))
        raise
    finally:
        if hasattr(provider, "close"):
            provider.close()
    add_cost(conn, analysis_id, "synthesize", usage)
    add_warnings(conn, analysis_id, warnings)
    a = get(conn, analysis_id)
    info = summary(conn, a["post_id"])
    images = vision.post_images(conn, home, a["post_id"])
    report = report_mod.build(
        analysis=a, post=info["post"], labels=rows, tree=tree, entities=entities.items,
        synthesis=synthesis, coverage=a["coverage"] or {},
        archive_utc=info["stats"]["archive_retrieved_utc"],
        images={"in_post": len(images), "described": len(ctx.images),
                "ignored_no_vision_model": len(images) if images and not models.get("vision")
                else 0})
    conn.execute("INSERT INTO analysis_reports (analysis_id, report, created) VALUES (?,?,?)",
                 (analysis_id, json.dumps(report, ensure_ascii=False), now_ts()))
    conn.commit()
    out = report_mod.write_export(conn, load_config(home), report, rows)
    _update(conn, analysis_id, status="done")
    log(f"Report written to {out}")
    return get(conn, analysis_id)


def get_report(conn: sqlite3.Connection, analysis_id: int) -> dict | None:
    row = conn.execute("SELECT report FROM analysis_reports WHERE analysis_id=? ORDER BY rowid "
                       "DESC LIMIT 1", (analysis_id,)).fetchone()
    return json.loads(row["report"]) if row else None


def export(conn: sqlite3.Connection, home: Path, analysis_id: int) -> Path:
    report = get_report(conn, analysis_id)
    if report is None:
        raise AnalysisError("This analysis has no report yet.")
    return report_mod.write_export(conn, load_config(home), report,
                                   labels(conn, home, analysis_id))


def change_goal(conn: sqlite3.Connection, analysis_id: int, *, option_id: str | None = None,
                text: str | None = None, situation: str | None = None) -> dict:
    """A new analysis with the same scan, entities, models and settings and a new goal. Its
    labels all come from the cache, so it pays only for the answer."""
    old = get(conn, analysis_id)
    if old is None:
        raise AnalysisError("That analysis does not exist.")
    if not old["scan"]:
        raise AnalysisError("This analysis has no scan yet.")
    now = now_ts()
    settings = {**old["settings"], "based_on": analysis_id}
    cur = conn.execute(
        "INSERT INTO analyses (post_id, created, goal, models, status, budget, cost, scan, "
        "entities, settings, warnings, updated) VALUES (?,?,?,?, 'awaiting_input', ?,?,?,?,?,?,?)",
        (old["post_id"], now, json.dumps(old["goal"]), json.dumps(old["models"]), old["budget"],
         json.dumps(empty_cost()), json.dumps(old["scan"]), json.dumps(old["entities"]),
         json.dumps(settings), json.dumps(old["warnings"]), now))
    conn.commit()
    return set_goal(conn, cur.lastrowid, option_id=option_id, text=text,
                    situation=old["goal"].get("user_situation") if situation is None
                    else situation)


def labels(conn: sqlite3.Connection, home: Path, analysis_id: int) -> list[dict]:
    """The analysis's verified labels (from the cache), in thread order, with Reddit ids."""
    a = get(conn, analysis_id)
    ctx, entities = _context(conn, home, a)
    targets, _ = ctx.targets(a["settings"]["skip_low_value"])
    found = label_pass.cached_labels(conn, ctx, targets, a["models"]["label"], entities)
    out = []
    for node in ctx.nodes:
        if node.cid in found:
            out.append({**found[node.cid], "comment_id": node.reddit_id, "score": node.score,
                        "reply_count": node.reply_count, "parent": node.parent,
                        "depth": node.depth, "author": node.author, "is_op": node.is_op,
                        "text": node.text})
    return out
