"""Provider presets. Every provider is reached through the OpenAI-compatible chat API.

Claude is reachable through OpenRouter, so there is no separate Anthropic provider.
"""

from __future__ import annotations

PRESETS: dict[str, dict] = {
    "openrouter": {
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "has_catalog": True,              # GET /models lists context length, prices, features
        "json_mode": "auto",              # decided per model from the catalog
        "key_hint": "Starts with sk-or-. Create one at openrouter.ai/keys.",
    },
    "deepseek": {
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com",
        "has_catalog": False,
        "json_mode": "json_object",
        "key_hint": "Create one at platform.deepseek.com/api_keys.",
        # deepseek-flash thinks by default; its hidden reasoning counts against max_tokens and
        # cut every long JSON answer short in the live run, so thinking is turned off
        "extra_body": {"thinking": {"type": "disabled"}},
    },
    "gemini": {
        "label": "Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "has_catalog": False,
        "json_mode": "json_schema",
        "key_hint": "Create one at aistudio.google.com/apikey.",
    },
    "custom": {
        "label": "Custom",
        "base_url": "http://localhost:11434/v1",
        "has_catalog": False,
        "json_mode": "json_object",
        "key_hint": "Any OpenAI-compatible server, for example Ollama or LM Studio. Local "
                    "servers usually need no key.",
    },
}

SLOTS = ("scan", "label", "synthesize", "vision")
JSON_MODES = ("auto", "json_schema", "json_object", "prompt")


def preset(provider_id: str) -> dict:
    if provider_id not in PRESETS:
        raise ValueError(f"unknown AI provider: {provider_id}")
    return PRESETS[provider_id]


def label(provider_id: str) -> str:
    return PRESETS.get(provider_id, {}).get("label", provider_id)
