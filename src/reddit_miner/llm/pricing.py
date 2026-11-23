"""Model facts (context length, prices, features), token estimates and costs.

Tokens are estimated as characters / 4, as everywhere else in reddit-miner. Prices are US
dollars per million tokens. OpenRouter's GET /models fills them in; for other providers the
user types them in Settings, stored per model.
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx

from .. import __version__

# Tests replace this with an httpx.MockTransport so the suite never touches the network.
TRANSPORT: httpx.BaseTransport | None = None

IMAGE_TOKENS = 1500          # rough input-token cost of one image, for estimates only
CATALOG_FILE = "ai_models_openrouter.json"
CATALOG_MAX_AGE = 7 * 86400


def est_tokens(text: str) -> int:
    return math.ceil(len(text or "") / 4)


@dataclass
class ModelInfo:
    id: str
    name: str = ""
    context_length: int | None = None
    input_per_m: float | None = None       # USD per million input tokens
    output_per_m: float | None = None      # USD per million output tokens
    json_schema: bool | None = None        # accepts response_format json_schema
    json_object: bool | None = None        # accepts response_format json_object
    vision: bool | None = None             # accepts image input
    source: str = "manual"                 # manual | catalog

    @property
    def priced(self) -> bool:
        return self.input_per_m is not None and self.output_per_m is not None

    def cost(self, input_tokens: int, output_tokens: int) -> float | None:
        if not self.priced:
            return None
        return (input_tokens * self.input_per_m + output_tokens * self.output_per_m) / 1e6

    def view(self) -> dict:
        return asdict(self) | {"priced": self.priced}


@dataclass
class Estimate:
    input_tokens: int
    output_tokens: int
    usd: float | None                       # None when the model has no prices
    notes: list[str] = field(default_factory=list)


def estimate(info: ModelInfo, input_text: str, output_tokens: int, images: int = 0) -> Estimate:
    tokens = est_tokens(input_text) + images * IMAGE_TOKENS
    notes = [] if info.priced else [f"No prices are set for {info.id}, so the cost is unknown."]
    return Estimate(tokens, output_tokens, info.cost(tokens, output_tokens), notes)


# ---- OpenRouter catalog --------------------------------------------------------------------

def _per_m(value) -> float | None:
    try:
        return round(float(value) * 1e6, 6) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def parse_catalog(payload: dict) -> list[ModelInfo]:
    models = []
    for row in payload.get("data") or []:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        pricing = row.get("pricing") or {}
        params = set(row.get("supported_parameters") or [])
        modalities = set(((row.get("architecture") or {}).get("input_modalities")) or [])
        context = row.get("context_length") or (row.get("top_provider") or {}).get(
            "context_length")
        models.append(ModelInfo(
            id=row["id"], name=row.get("name") or row["id"],
            context_length=int(context) if context else None,
            input_per_m=_per_m(pricing.get("prompt")),
            output_per_m=_per_m(pricing.get("completion")),
            json_schema="structured_outputs" in params,
            json_object="response_format" in params or "structured_outputs" in params,
            vision="image" in modalities, source="catalog"))
    return sorted(models, key=lambda m: m.id)


def fetch_catalog(base_url: str, timeout: float = 30.0) -> list[ModelInfo]:
    """GET <base>/models. OpenRouter needs no key for this."""
    with httpx.Client(timeout=timeout, transport=TRANSPORT,
                      headers={"User-Agent": f"reddit-miner/{__version__}"}) as client:
        reply = client.get(base_url.rstrip("/") + "/models")
        reply.raise_for_status()
        return parse_catalog(reply.json())


def load_catalog(home: Path, base_url: str, refresh: bool = False) -> tuple[list[ModelInfo], int]:
    """The cached catalog (refreshed when older than a week or when asked).
    Returns (models, fetched_at). Raises httpx.HTTPError when it must be fetched and cannot."""
    path = Path(home) / CATALOG_FILE
    cached: dict = {}
    if path.is_file():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cached = {}
    fresh = cached.get("fetched_at", 0) > time.time() - CATALOG_MAX_AGE
    if cached.get("models") and fresh and not refresh:
        return [ModelInfo(**m) for m in cached["models"]], int(cached["fetched_at"])
    models = fetch_catalog(base_url)
    fetched_at = int(time.time())
    path.write_text(json.dumps({"fetched_at": fetched_at,
                                "models": [asdict(m) for m in models]}), encoding="utf-8")
    return models, fetched_at


def cached_catalog(home: Path) -> dict[str, ModelInfo]:
    """Whatever catalog is on disk, without any network access."""
    path = Path(home) / CATALOG_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {m["id"]: ModelInfo(**m) for m in data.get("models") or []}
    except (OSError, ValueError, TypeError):
        return {}
