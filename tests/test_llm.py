"""Thread mode, phase 2: the provider layer. Presets, keys, pricing, the structured-output
ladder, reasoning stripping, repair, retries and errors. All against FakeLLMServer; no test
touches the network or the real credential store."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from reddit_miner.llm import keys, pricing
from reddit_miner.llm import settings as ai_settings
from reddit_miner.llm.fake import FAKE_MODEL, FakeLLMServer, FakeProvider, canned
from reddit_miner.llm.openai_compat import OpenAICompatibleProvider
from reddit_miner.llm.provider import (LLMError, StructuredOutputError, Usage, extract_json,
                                       image_part, strip_reasoning, text_part)

from conftest import load_fixture


class Answer(BaseModel):
    summary: str
    count: int


class Label(BaseModel):
    cid: str
    quote: str | None = None


class Labels(BaseModel):
    labels: list[Label]


GOOD = {"summary": "People like it", "count": 3}


def make(server=None, **kw):
    server = server or FakeLLMServer()
    return server, FakeProvider(server, **kw)


# ---- helpers ---------------------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ('{"a": 1}', {"a": 1}),
    ('```json\n{"a": 1}\n```', {"a": 1}),
    ('Sure, here it is: {"a": {"b": "x}y"}} and more text {"c": 2}', {"a": {"b": "x}y"}}),
    ("<think>maybe {not this}</think>\n[1, 2]", [1, 2]),
    ("<THINKING>\n{\"wrong\": true}\n</THINKING>{\"a\": 1}", {"a": 1}),
    ("{broken {\"a\": 1}", {"a": 1}),
])
def test_extract_json_finds_the_first_json_block(text, expected):
    assert extract_json(text) == expected


@pytest.mark.parametrize("text", ["", "no json here", "<think>{\"a\": 1} still thinking"])
def test_extract_json_without_json_raises(text):
    with pytest.raises(ValueError):
        extract_json(text)


def test_strip_reasoning():
    assert strip_reasoning("<think>a\nb</think>\n\nOK") == "OK"
    assert strip_reasoning("<think>never closed and no answer") == ""
    assert strip_reasoning(None) == ""


def test_usage_adds_up_and_unknown_cost_stays_unknown():
    a = Usage(10, 5, 0.01, False, 1, ["m1"])
    b = Usage(20, 7, 0.02, True, 1, ["m2"])
    total = a + b
    assert (total.input_tokens, total.output_tokens, total.calls) == (30, 12, 2)
    assert total.usd == pytest.approx(0.03) and total.estimated and total.models == ["m1", "m2"]
    assert (a + Usage(1, 1, None, False, 1, ["m3"])).usd is None


# ---- the structured output ladder ----------------------------------------------------------

def test_good_reply_with_json_schema_mode_and_cost_from_prices():
    server, provider = make()
    server.reply(canned.good(GOOD))
    obj, usage = provider.complete_json("You summarise.", "the text", Answer, "scan")
    assert obj == Answer(**GOOD)
    body = server.requests[0]
    assert body["model"] == FAKE_MODEL
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"]["required"] == ["summary", "count"]
    assert "JSON schema" in body["messages"][0]["content"]       # weak models see it too
    assert body["usage"] == {"include": True}                     # OpenRouter reports cost
    assert usage.calls == 1 and not usage.estimated
    assert usage.usd == pytest.approx((usage.input_tokens * 1 + usage.output_tokens * 2) / 1e6)
    assert server.headers_seen[0]["authorization"] == "Bearer sk-fake-key-1234"


def test_cost_reported_by_the_api_wins():
    server, provider = make()
    server.cost = 0.0042
    server.reply(canned.good(GOOD))
    assert provider.complete_json("s", "u", Answer, "scan")[1].usd == 0.0042


def test_missing_usage_is_estimated_from_characters():
    server, provider = make()
    server.usage = False
    server.reply(canned.good(GOOD))
    usage = provider.complete_json("s", "x" * 400, Answer, "scan")[1]
    assert usage.estimated and usage.input_tokens >= 100 and usage.output_tokens > 0


def test_json_object_and_prompt_modes():
    server, provider = make(json_mode="json_object")
    server.reply(canned.good(GOOD))
    provider.complete_json("s", "u", Answer, "scan")
    assert server.requests[-1]["response_format"] == {"type": "json_object"}
    server2, provider2 = make(json_mode="prompt")
    server2.reply("Here is the result:\n" + canned.good(GOOD) + "\nDone.")
    assert provider2.complete_json("s", "u", Answer, "scan")[0].count == 3
    assert "response_format" not in server2.requests[-1]


def test_rejected_formats_step_down_the_ladder_and_are_remembered():
    server, provider = make()
    server.reject_formats = {"json_schema", "json_object"}
    server.reply(canned.good(GOOD), canned.good(GOOD))
    assert provider.complete_json("s", "u", Answer, "scan")[0].summary == "People like it"
    kinds = [(r.get("response_format") or {}).get("type") for r in server.requests]
    assert kinds == ["json_schema", "json_object", None]
    provider.complete_json("s", "u", Answer, "scan")
    assert "response_format" not in server.requests[-1]           # starts at the working rung
    assert len(server.requests) == 4


def test_reasoning_wrapped_reply_is_parsed():
    server, provider = make()
    server.reply(canned.with_reasoning(GOOD))
    assert provider.complete_json("s", "u", Answer, "scan")[0] == Answer(**GOOD)


def test_repairable_reply_gets_one_repair_call_with_the_error():
    server, provider = make()
    server.reply(*canned.repairable(GOOD, drop="count"))
    obj, usage = provider.complete_json("s", "u", Answer, "scan")
    assert obj.count == 3 and usage.calls == 2
    repair = server.requests[1]["messages"]
    assert repair[-2]["role"] == "assistant" and "count" not in repair[-2]["content"]
    assert "did not match the schema" in repair[-1]["content"]
    assert "count: Field required" in repair[-1]["content"]


def test_malformed_twice_fails_with_usage_kept():
    server, provider = make()
    server.reply(canned.malformed(), canned.malformed())
    with pytest.raises(StructuredOutputError) as info:
        provider.complete_json("s", "u", Answer, "scan")
    err = info.value
    assert err.kind == "bad_output" and "required shape" in err.message
    assert "not valid JSON" in err.details and err.usage.calls == 2
    assert len(server.requests) == 2


def test_wrong_id_and_fake_quote_pass_validation_for_the_verifier_to_catch():
    good = {"labels": [{"cid": "c1", "quote": "real words"}]}
    server, provider = make()
    server.reply(canned.wrong_id(good), canned.fake_quote(good))
    assert provider.complete_json("s", "u", Labels, "label")[0].labels[0].cid == "c99999"
    quote = provider.complete_json("s", "u", Labels, "label")[0].labels[0].quote
    assert quote == "this sentence was never written by anyone"


# ---- retries and plain errors --------------------------------------------------------------

def test_429_and_5xx_are_retried_with_backoff(monkeypatch):
    waits = []
    monkeypatch.setattr("reddit_miner.llm.openai_compat._sleep", waits.append)
    server, provider = make()
    server.reply(canned.http(429, retry_after="7"), canned.http(503), canned.good(GOOD))
    assert provider.complete_json("s", "u", Answer, "scan")[0].count == 3
    assert waits == [7.0, 4.0]


def test_persistent_rate_limit_is_a_plain_error():
    server, provider = make()
    server.default = lambda body: canned.http(429)
    with pytest.raises(LLMError) as info:
        provider.complete_json("s", "u", Answer, "scan")
    assert info.value.kind == "rate_limit" and "parallel batches" in info.value.message
    assert len(server.requests) == 5


@pytest.mark.parametrize("status, text, kind, words", [
    (401, "invalid key", "auth", "refused the API key"),
    (402, "insufficient credits", "credits", "no credit left"),
    (404, "no endpoints", "model", "does not know the model"),
    (400, "fake/x is not a valid model ID", "model", "does not know the model"),
])
def test_http_errors_become_plain_messages(status, text, kind, words):
    server, provider = make(json_mode="prompt")
    server.reply(canned.http(status, text=text))
    with pytest.raises(LLMError) as info:
        provider.complete_text("s", "u", "scan")
    assert info.value.kind == kind and words in info.value.message
    assert str(status) in info.value.details


def test_network_errors_are_retried_then_reported():
    calls = []

    def down(request):
        calls.append(1)
        raise httpx.ConnectError("offline", request=request)

    provider = OpenAICompatibleProvider(
        provider_id="deepseek", base_url="https://api.deepseek.com", api_key="k",
        slots={"scan": "deepseek-chat"}, models={}, json_modes={},
        transport=httpx.MockTransport(down))
    with pytest.raises(LLMError) as info:
        provider.complete_text("s", "u", "scan")
    assert info.value.kind == "network" and "could not be reached" in info.value.message
    assert len(calls) == 5


def test_missing_key_and_missing_model_are_config_errors():
    server, provider = make(api_key=None)
    with pytest.raises(LLMError) as info:
        provider.complete_text("s", "u", "scan")
    assert info.value.kind == "config" and "No API key" in info.value.message
    assert server.requests == []
    server, provider = make()
    with pytest.raises(LLMError) as info:
        provider.complete_json("s", "u", Answer, "vision")
    assert info.value.kind == "config" and "vision model" in info.value.message


def test_deepseek_calls_turn_thinking_off():
    server, provider = make(provider_id="deepseek", json_mode="json_object")
    server.reply(canned.good(GOOD))
    provider.complete_json("s", "u", Answer, "scan")
    assert server.requests[0]["thinking"] == {"type": "disabled"}
    server2, provider2 = make()
    server2.reply(canned.good(GOOD))
    provider2.complete_json("s", "u", Answer, "scan")
    assert "thinking" not in server2.requests[0]        # only the DeepSeek preset adds it


def test_custom_servers_work_without_a_key():
    server, provider = make(provider_id="custom", api_key=None)
    server.reply("OK")
    assert provider.complete_text("s", "u", "scan")[0] == "OK"
    assert "authorization" not in server.headers_seen[0]
    assert "usage" not in server.requests[0]          # only OpenRouter gets usage.include


def test_images_go_as_base64_image_url_parts(tmp_path):
    image = tmp_path / "a.png"
    image.write_bytes(b"\x89PNG fake bytes")
    server, provider = make(slots={"scan": FAKE_MODEL, "vision": "fake/vision-1"})
    server.reply(canned.good(GOOD))
    user = [text_part("Describe this image."), image_part(Path(image), "image/png")]
    provider.complete_json("s", user, Answer, "vision")
    content = server.requests[0]["messages"][1]["content"]
    assert server.requests[0]["model"] == "fake/vision-1"
    assert content[0] == {"type": "text", "text": "Describe this image."}
    url = content[1]["image_url"]["url"]
    assert content[1]["type"] == "image_url" and url.startswith("data:image/png;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == b"\x89PNG fake bytes"


# ---- keys ------------------------------------------------------------------------------------

def test_keys_go_to_the_credential_store_only(home, offline_ai):
    keys.set_key("openrouter", "  sk-or-v1-abcdef123456  ")
    assert keys.get_key("openrouter") == "sk-or-v1-abcdef123456"
    assert offline_ai.store == {("reddit-miner", "api-key:openrouter"): "sk-or-v1-abcdef123456"}
    assert keys.key_hint("sk-or-v1-abcdef123456") == "•" * 8 + "3456"
    assert keys.get_key("deepseek") is None
    keys.delete_key("openrouter")
    keys.delete_key("openrouter")                     # deleting twice is fine
    assert keys.get_key("openrouter") is None
    with pytest.raises(keys.KeyStoreError):
        keys.set_key("openrouter", "   ")


# ---- pricing and the OpenRouter catalog ----------------------------------------------------

def test_catalog_parsing_from_recorded_openrouter_models():
    models = {m.id: m for m in pricing.parse_catalog(load_fixture("openrouter_models.json"))}
    assert len(models) == 6
    flash = models["deepseek/deepseek-v4-flash"]
    assert flash.context_length == 1048576 and flash.input_per_m == pytest.approx(0.09)
    assert flash.output_per_m == pytest.approx(0.18)
    assert flash.json_schema and flash.json_object and not flash.vision
    qwen = models["qwen/qwen3.7-flash"]
    assert not qwen.json_schema and qwen.json_object and qwen.vision
    llama = models["meta-llama/llama-3.1-70b-instruct"]
    assert not llama.json_schema and not llama.json_object
    assert models["google/gemini-2.5-flash-lite"].vision


def test_estimate_and_cost():
    info = pricing.ModelInfo(id="m", input_per_m=0.5, output_per_m=1.5)
    est = pricing.estimate(info, "x" * 4000, 500, images=2)
    assert est.input_tokens == 1000 + 2 * pricing.IMAGE_TOKENS
    assert est.usd == pytest.approx((4000 * 0.5 + 500 * 1.5) / 1e6) and est.notes == []
    unknown = pricing.estimate(pricing.ModelInfo(id="m2"), "abc", 10)
    assert unknown.usd is None and "No prices" in unknown.notes[0]


def test_catalog_is_fetched_once_and_cached(home, monkeypatch):
    server = FakeLLMServer()
    server.catalog = load_fixture("openrouter_models.json")["data"]
    monkeypatch.setattr(pricing, "TRANSPORT", server.transport())
    models, fetched = pricing.load_catalog(home, "https://openrouter.ai/api/v1")
    assert len(models) == 6 and fetched > 0
    assert len(server.headers_seen) == 1 and "authorization" not in server.headers_seen[0]
    pricing.load_catalog(home, "https://openrouter.ai/api/v1")
    assert len(server.headers_seen) == 1                       # from the cache
    pricing.load_catalog(home, "https://openrouter.ai/api/v1", refresh=True)
    assert len(server.headers_seen) == 2
    assert "anthropic/claude-haiku-5.5" in pricing.cached_catalog(home)


# ---- settings ------------------------------------------------------------------------------

def test_settings_defaults_round_trip_and_slot_fallback(home):
    s = ai_settings.load(home)
    assert (s.provider, s.parallel_batches, s.budget_usd, s.skip_low_value) == \
        ("openrouter", 2, 0.5, True)
    assert s.active.base_url == "https://openrouter.ai/api/v1" and s.model_for("scan") is None
    s.active.slots["scan"] = "deepseek/deepseek-v4-flash"
    s.providers["deepseek"].slots["label"] = "deepseek-chat"
    s.providers["deepseek"].models["deepseek-chat"] = {"input_per_m": 0.27, "output_per_m": 1.1,
                                                       "context_length": 64000}
    s.budget_usd = 0.25
    s = ai_settings.save(home, s)
    assert s.model_for("label") == s.model_for("synthesize") == "deepseek/deepseek-v4-flash"
    assert s.model_for("vision") is None and s.budget_usd == 0.25
    s.provider = "deepseek"
    assert s.model_for("scan") == "deepseek-chat"              # each provider keeps its own
    text = (home / "config.yaml").read_text(encoding="utf-8")
    assert "salt: test-salt" in text and "deepseek-chat" in text


def test_model_info_and_json_mode(home):
    (home / pricing.CATALOG_FILE).write_text(json.dumps({"fetched_at": 1, "models": [
        m.__dict__ for m in pricing.parse_catalog(load_fixture("openrouter_models.json"))]}))
    s = ai_settings.load(home)
    assert ai_settings.json_mode_for(home, s, "deepseek/deepseek-v4-flash") == "json_schema"
    assert ai_settings.json_mode_for(home, s, "qwen/qwen3.7-flash") == "json_object"
    assert ai_settings.json_mode_for(home, s, "meta-llama/llama-3.1-70b-instruct") == "prompt"
    assert ai_settings.json_mode_for(home, s, "someone/unknown-model") == "json_object"
    s.active.models["qwen/qwen3.7-flash"] = {"json_mode": "prompt", "input_per_m": 0.05}
    assert ai_settings.json_mode_for(home, s, "qwen/qwen3.7-flash") == "prompt"
    info = ai_settings.model_info(home, s, "qwen/qwen3.7-flash")
    assert info.input_per_m == 0.05 and info.output_per_m == pytest.approx(0.13)
    assert ai_settings.json_mode_for(home, s, "x", "deepseek") == "json_object"
    assert ai_settings.json_mode_for(home, s, "x", "gemini") == "json_schema"


@pytest.mark.parametrize("entry, error", [
    ({"context_length": 0}, "more than 0"),
    ({"input_per_m": -1}, "negative"),
    ({"json_mode": "xml"}, "Unknown"),
])
def test_bad_model_entries_are_refused(entry, error):
    with pytest.raises(ValueError) as info:
        ai_settings.clean_model_entry(entry)
    assert error in str(info.value)


def test_provider_from_settings_uses_the_stored_key_and_slots(home, monkeypatch):
    s = ai_settings.load(home)
    s.provider = "deepseek"
    s.providers["deepseek"].slots["scan"] = "deepseek-chat"
    s.providers["deepseek"].models["deepseek-chat"] = {"input_per_m": 0.27, "output_per_m": 1.1}
    ai_settings.save(home, s)
    keys.set_key("deepseek", "sk-deep-secret")
    server = FakeLLMServer()
    server.reply("OK")
    monkeypatch.setattr("reddit_miner.llm.openai_compat.TRANSPORT", server.transport())
    provider = OpenAICompatibleProvider.from_settings(home)
    assert provider.name == "DeepSeek" and provider.model_for("label") == "deepseek-chat"
    assert provider.json_modes == {"deepseek-chat": "json_object"}
    text, usage = provider.complete_text("s", "Reply OK", "scan")
    assert text == "OK" and usage.usd is not None
    assert server.headers_seen[0]["authorization"] == "Bearer sk-deep-secret"
    assert "sk-deep-secret" not in (home / "config.yaml").read_text(encoding="utf-8")
