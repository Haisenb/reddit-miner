"""AI settings in config.yaml under `ai:`. Never the API key: that is in the credential store.

    ai:
      provider: openrouter
      parallel_batches: 2
      budget_usd: 0.5
      skip_low_value: true
      providers:
        openrouter:
          base_url: https://openrouter.ai/api/v1
          slots: {scan: <model>, label: <model>, synthesize: <model>, vision: <model or null>}
          models:            # per model: what the user typed (prices, context, features)
            <model id>: {context_length: ..., input_per_m: ..., output_per_m: ...,
                         json_mode: auto, vision: false}

Each provider keeps its own base URL, slots and models, so switching back and forth keeps them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ..config import load_config, update_config
from .presets import JSON_MODES, PRESETS, SLOTS, preset
from .pricing import ModelInfo, cached_catalog

DEFAULTS = {"provider": "openrouter", "parallel_batches": 2, "budget_usd": 0.50,
            "skip_low_value": True}
MODEL_FIELDS = ("context_length", "input_per_m", "output_per_m", "json_mode", "vision")


@dataclass
class ProviderSettings:
    id: str
    base_url: str
    slots: dict[str, str | None] = field(default_factory=dict)
    models: dict[str, dict] = field(default_factory=dict)


@dataclass
class AISettings:
    provider: str
    parallel_batches: int
    budget_usd: float
    skip_low_value: bool
    providers: dict[str, ProviderSettings]

    @property
    def active(self) -> ProviderSettings:
        return self.providers[self.provider]

    def model_for(self, slot: str) -> str | None:
        """The model id for a slot. Scan, label and synthesize fall back to each other (the
        default is one model for all three); vision has no fallback."""
        slots = self.active.slots
        if slot == "vision":
            return slots.get("vision") or None
        for name in (slot, "scan", "label", "synthesize"):
            if slots.get(name):
                return slots[name]
        return None


def _raw(home: Path) -> dict:
    load_config(home)
    data = yaml.safe_load((Path(home) / "config.yaml").read_text(encoding="utf-8")) or {}
    return data.get("ai") or {}


def load(home: Path) -> AISettings:
    raw = _raw(home)
    providers = {}
    for pid, info in PRESETS.items():
        stored = (raw.get("providers") or {}).get(pid) or {}
        slots = {s: (stored.get("slots") or {}).get(s) or None for s in SLOTS}
        providers[pid] = ProviderSettings(
            id=pid, base_url=str(stored.get("base_url") or info["base_url"]),
            slots=slots, models=dict(stored.get("models") or {}))
    provider = raw.get("provider") if raw.get("provider") in PRESETS else DEFAULTS["provider"]
    return AISettings(
        provider=provider,
        parallel_batches=max(1, min(8, int(raw.get("parallel_batches") or
                                           DEFAULTS["parallel_batches"]))),
        budget_usd=float(raw.get("budget_usd") if raw.get("budget_usd") is not None
                         else DEFAULTS["budget_usd"]),
        skip_low_value=bool(raw.get("skip_low_value", DEFAULTS["skip_low_value"])),
        providers=providers)


def save(home: Path, settings: AISettings) -> AISettings:
    data = {
        "provider": settings.provider,
        "parallel_batches": settings.parallel_batches,
        "budget_usd": settings.budget_usd,
        "skip_low_value": settings.skip_low_value,
        "providers": {pid: {"base_url": p.base_url, "slots": p.slots, "models": p.models}
                      for pid, p in settings.providers.items()},
    }
    update_config(home, ai=data)
    return load(home)


def clean_model_entry(entry: dict) -> dict:
    """Keep only known fields with sensible values (prices >= 0, context > 0)."""
    out: dict = {}
    for key in MODEL_FIELDS:
        value = entry.get(key)
        if value in (None, ""):
            continue
        if key == "context_length":
            value = int(value)
            if value <= 0:
                raise ValueError("The context length must be more than 0.")
        elif key in ("input_per_m", "output_per_m"):
            value = float(value)
            if value < 0:
                raise ValueError("Prices cannot be negative.")
        elif key == "json_mode":
            if value not in JSON_MODES:
                raise ValueError(f"Unknown structured-output mode: {value}")
        elif key == "vision":
            value = bool(value)
        out[key] = value
    return out


def model_info(home: Path, settings: AISettings, model_id: str,
               provider_id: str | None = None) -> ModelInfo:
    """What is known about a model: the OpenRouter catalog (if any), overridden by what the
    user typed in Settings."""
    pid = provider_id or settings.provider
    info = ModelInfo(id=model_id)
    if preset(pid)["has_catalog"]:
        info = cached_catalog(home).get(model_id) or info
    typed = settings.providers[pid].models.get(model_id) or {}
    for key in ("context_length", "input_per_m", "output_per_m"):
        if typed.get(key) is not None:
            setattr(info, key, typed[key])
            info.source = "manual" if info.source != "catalog" else "catalog+manual"
    if typed.get("vision") is not None:
        info.vision = bool(typed["vision"])
    return info


def json_mode_for(home: Path, settings: AISettings, model_id: str,
                  provider_id: str | None = None) -> str:
    """The first rung of the structured-output ladder for this model."""
    pid = provider_id or settings.provider
    typed = (settings.providers[pid].models.get(model_id) or {}).get("json_mode")
    if typed and typed != "auto":
        return typed
    default = preset(pid)["json_mode"]
    if default != "auto":
        return default
    info = model_info(home, settings, model_id, pid)
    if info.json_schema:
        return "json_schema"
    if info.json_object or info.json_object is None:
        return "json_object"
    return "prompt"
