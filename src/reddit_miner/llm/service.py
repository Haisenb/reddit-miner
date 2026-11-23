"""What the Settings screen and `reddit-miner ai test` need: a safe view of the AI settings
(never the key itself), saving them, and a tiny connection test."""

from __future__ import annotations

import time
from pathlib import Path

from . import keys
from . import settings as ai_settings
from .openai_compat import OpenAICompatibleProvider
from .presets import PRESETS, SLOTS
from .provider import LLMError

TEST_SYSTEM = "This is a connection test from reddit-miner."
TEST_USER = "Reply with the single word OK."


def view(home: Path) -> dict:
    s = ai_settings.load(home)
    providers = []
    for pid, info in PRESETS.items():
        p = s.providers[pid]
        try:
            key = keys.get_key(pid)
            key_state = {"set": bool(key), "hint": keys.key_hint(key), "error": None}
        except keys.KeyStoreError as exc:
            key_state = {"set": False, "hint": None, "error": str(exc)}
        providers.append({
            "id": pid, "label": info["label"], "default_base_url": info["base_url"],
            "has_catalog": info["has_catalog"], "key_help": info["key_hint"],
            "base_url": p.base_url, "slots": p.slots, "models": p.models, "key": key_state})
    resolved = {}
    for slot in SLOTS:
        model = s.model_for(slot)
        resolved[slot] = None if not model else {
            "model": model, "info": ai_settings.model_info(home, s, model).view(),
            "json_mode": ai_settings.json_mode_for(home, s, model)}
    return {"provider": s.provider, "provider_label": PRESETS[s.provider]["label"],
            "parallel_batches": s.parallel_batches, "budget_usd": s.budget_usd,
            "skip_low_value": s.skip_low_value, "providers": providers, "resolved": resolved,
            "slots": list(SLOTS)}


def update(home: Path, *, provider: str | None = None, base_url: str | None = None,
           slots: dict | None = None, models: dict | None = None,
           parallel_batches: int | None = None, budget_usd: float | None = None,
           skip_low_value: bool | None = None) -> dict:
    """Change the given settings. `base_url`, `slots` and `models` apply to `provider` (or the
    active provider). Raises ValueError with a plain message for bad values."""
    s = ai_settings.load(home)
    if provider is not None:
        if provider not in PRESETS:
            raise ValueError("Choose one of the listed AI providers.")
        s.provider = provider
    target = s.active
    if base_url is not None:
        url = base_url.strip().rstrip("/") or PRESETS[target.id]["base_url"]
        if not url.startswith(("https://", "http://")):
            raise ValueError("The base URL must start with https:// (or http:// for a server "
                             "on this computer).")
        target.base_url = url
    if slots is not None:
        for slot in SLOTS:
            if slot in slots:
                value = (slots[slot] or "").strip() or None
                target.slots[slot] = value
    if models is not None:
        target.models = {str(mid).strip(): ai_settings.clean_model_entry(entry or {})
                         for mid, entry in models.items() if str(mid).strip()}
    if parallel_batches is not None:
        if not 1 <= int(parallel_batches) <= 8:
            raise ValueError("Parallel batches must be between 1 and 8.")
        s.parallel_batches = int(parallel_batches)
    if budget_usd is not None:
        if not 0 < float(budget_usd) <= 100:
            raise ValueError("The budget cap must be more than $0 and at most $100.")
        s.budget_usd = round(float(budget_usd), 4)
    if skip_low_value is not None:
        s.skip_low_value = bool(skip_low_value)
    ai_settings.save(home, s)
    return view(home)


def test_connection(home: Path, slot: str = "scan", provider_id: str | None = None) -> dict:
    """Send one tiny request. Returns the reply, or raises LLMError with a plain message."""
    if slot not in SLOTS:
        raise LLMError("Unknown model slot.", slot, "config")
    provider = OpenAICompatibleProvider.from_settings(home, provider_id, timeout=60.0)
    try:
        started = time.monotonic()
        reply, usage = provider.complete_text(TEST_SYSTEM, TEST_USER, slot, max_tokens=256)
        took = time.monotonic() - started
    finally:
        provider.close()
    note = None if reply.strip() else ("The model answered, but its reply was empty (it may "
                                       "have used all its room for reasoning).")
    return {"provider": provider.name, "base_url": provider.base_url,
            "model": provider.model_for(slot), "slot": slot, "reply": reply[:300],
            "note": note, "seconds": round(took, 2), "usage": usage.view()}
