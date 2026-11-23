"""Pass 0: describe the post's images once with the vision model, so text-only models can use
them. One call for all images that are not cached yet; descriptions are cached per (image
sha256, schema version, model) in analysis_media."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from ..db import now_ts
from ..llm.pricing import IMAGE_TOKENS, ModelInfo, est_tokens
from ..llm.provider import Provider, Usage, image_part, text_part
from ..media import list_media
from .budget import Budget
from .schemas import SCHEMA_VERSION, VisionResult

PROMPT = (Path(__file__).parent / "prompts" / "thread_vision.md").read_text(encoding="utf-8")
MAX_REQUEST_BYTES = 15 * 1024 * 1024     # all images of one call, before base64
OUTPUT_TOKENS_PER_IMAGE = 900


def _system(count: int) -> str:
    body = PROMPT.split("-->", 1)[1].strip()
    return body.replace("$count", str(count))


def post_images(conn: sqlite3.Connection, home: Path, post_id: str) -> list[dict]:
    """Downloaded images, largest first, each with its sha256."""
    out = []
    for m in list_media(conn, post_id):
        path = Path(home) / (m["local_path"] or "")
        if m["status"] != "ok" or not path.is_file():
            continue
        data = path.read_bytes()
        out.append({"position": m["position"], "caption": m["caption"], "mime": m["mime"],
                    "path": path, "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest()})
    return sorted(out, key=lambda i: -i["bytes"])


def cached(conn: sqlite3.Connection, images: list[dict], model: str) -> dict[int, dict]:
    found = {}
    for image in images:
        row = conn.execute("SELECT description FROM analysis_media WHERE image_sha256=? AND "
                           "schema_version=? AND model=?",
                           (image["sha256"], SCHEMA_VERSION, model)).fetchone()
        if row:
            found[image["position"]] = json.loads(row["description"])
    return found


def plan(images: list[dict], info: ModelInfo) -> tuple[list[dict], list[dict]]:
    """(images that fit one call, images left out) by request size and context."""
    room = int((info.context_length or 32000) * 0.5)
    fit, left, size, tokens = [], [], 0, 0
    for image in images:
        if size + image["bytes"] <= MAX_REQUEST_BYTES and tokens + IMAGE_TOKENS <= room:
            fit.append(image)
            size += image["bytes"]
            tokens += IMAGE_TOKENS
        else:
            left.append(image)
    return fit, left


def user_content(post_title: str, post_body: str, images: list[dict]) -> list[dict]:
    body = post_body[:4000] if post_body else "(no text)"
    parts = [text_part(f'POST TITLE: "{post_title}"\nPOST TEXT: {body}\n\n'
                       f"The images follow. Use these numbers as position.")]
    for image in sorted(images, key=lambda i: i["position"]):
        caption = f' (caption: "{image["caption"]}")' if image.get("caption") else ""
        parts.append(text_part(f"Image {image['position']}{caption}:"))
        parts.append(image_part(image["path"], image["mime"] or "image/png"))
    return parts


def estimate(images: list[dict], info: ModelInfo) -> dict:
    tokens_in = est_tokens(_system(len(images))) + 1500 + len(images) * IMAGE_TOKENS
    tokens_out = len(images) * OUTPUT_TOKENS_PER_IMAGE
    return {"images": len(images), "input_tokens": tokens_in, "output_tokens": tokens_out,
            "usd": info.cost(tokens_in, tokens_out)}


def describe(conn: sqlite3.Connection, home: Path, provider: Provider, ctx, info: ModelInfo,
             budget: Budget) -> tuple[list[dict], Usage, list[str]]:
    """Fill ctx.images. Returns (images, usage, warnings). Raises BudgetReached before the call
    when the budget does not allow it; a failed call is a warning, not an error."""
    model = provider.model_for("vision")
    images = post_images(conn, home, ctx.post["reddit_id"])
    usage, warnings = Usage(), []
    if not images or not model:
        return [], usage, warnings
    have = cached(conn, images, model)
    todo, left = plan([i for i in images if i["position"] not in have], info)
    if left:
        warnings.append(f"{len(left)} image(s) were too large to send to the vision model "
                        "and are ignored.")
    if todo:
        est = estimate(todo, info)
        budget.require(est["usd"] or 0.0)
        try:
            result, call_usage = provider.complete_json(
                _system(len(todo)), user_content(ctx.post["title"], ctx.post["body"], todo),
                VisionResult, "vision", max_tokens=min(8192, 600 + est["output_tokens"] * 2))
        except Exception as exc:   # noqa: BLE001 - a vision failure must not stop the analysis
            failed_usage = getattr(exc, "usage", Usage())
            budget.settle(est["usd"] or 0.0, failed_usage)
            usage = usage + failed_usage
            message = getattr(exc, "message", str(exc))
            warnings.append(f"The vision model could not describe the image(s), so they are "
                            f"ignored: {message}")
        else:
            budget.settle(est["usd"] or 0.0, call_usage)
            usage = usage + call_usage
            sent = {i["position"]: i for i in todo}
            for d in result.images:
                if d.position in sent and d.position not in have:
                    desc = d.model_dump()
                    have[d.position] = desc
                    conn.execute(
                        "INSERT OR REPLACE INTO analysis_media (post_id, position, image_sha256, "
                        "schema_version, model, description, created) VALUES (?,?,?,?,?,?,?)",
                        (ctx.post["reddit_id"], d.position, sent[d.position]["sha256"],
                         SCHEMA_VERSION, model, json.dumps(desc, ensure_ascii=False), now_ts()))
            conn.commit()
            missing = [p for p in sent if p not in have]
            if missing:
                warnings.append(f"The vision model did not describe image(s) "
                                f"{', '.join(map(str, missing))}.")
    ctx.images = [{"position": i["position"], "caption": i["caption"],
                   "description": have[i["position"]]}
                  for i in sorted(images, key=lambda i: i["position"]) if i["position"] in have]
    return ctx.images, usage, warnings


def load_cached_into(conn: sqlite3.Connection, home: Path, ctx, model: str | None) -> None:
    """Later passes reuse the descriptions without any model call."""
    if not model:
        return
    images = post_images(conn, home, ctx.post["reddit_id"])
    have = cached(conn, images, model)
    ctx.images = [{"position": i["position"], "caption": i["caption"],
                   "description": have[i["position"]]}
                  for i in sorted(images, key=lambda i: i["position"]) if i["position"] in have]
