"""Thread mode, phase 2: the AI provider settings API, key storage through it, the connection
test and `reddit-miner ai test`. No network, no real credential store."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from reddit_miner import server
from reddit_miner.cli import app
from reddit_miner.llm import openai_compat, pricing
from reddit_miner.llm.fake import FakeLLMServer, canned

from conftest import load_fixture

runner = CliRunner()
SECRET = "sk-or-v1-0123456789abcdef-SECRET"


@pytest.fixture
def llm(monkeypatch):
    fake = FakeLLMServer()
    fake.catalog = load_fixture("openrouter_models.json")["data"]
    monkeypatch.setattr(openai_compat, "TRANSPORT", fake.transport())
    monkeypatch.setattr(pricing, "TRANSPORT", fake.transport())
    return fake


@pytest.fixture
def client(home, llm):
    with TestClient(server.create_app(home, start_worker=False)) as test_client:
        yield test_client


def configure(client, **extra):
    body = {"provider": "openrouter", "slots": {"scan": "deepseek/deepseek-v4-flash"}, **extra}
    reply = client.put("/api/ai/settings", json=body)
    assert reply.status_code == 200, reply.text
    return reply.json()


def test_settings_view_defaults(client):
    view = client.get("/api/ai/settings").json()
    assert view["provider"] == "openrouter" and view["provider_label"] == "OpenRouter"
    assert [p["id"] for p in view["providers"]] == ["openrouter", "deepseek", "gemini", "custom"]
    assert view["providers"][0]["base_url"] == "https://openrouter.ai/api/v1"
    assert view["providers"][1]["base_url"] == "https://api.deepseek.com"
    assert view["providers"][2]["base_url"] == \
        "https://generativelanguage.googleapis.com/v1beta/openai/"
    assert all(p["key"] == {"set": False, "hint": None, "error": None} for p in view["providers"])
    assert (view["parallel_batches"], view["budget_usd"], view["skip_low_value"]) == (2, 0.5, True)
    assert view["slots"] == ["scan", "label", "synthesize", "vision"]
    assert view["resolved"]["scan"] is None


def test_key_is_stored_masked_and_never_returned_or_written(client, home, offline_ai):
    reply = client.put("/api/ai/key", json={"provider": "openrouter", "key": SECRET})
    assert reply.status_code == 200 and SECRET not in reply.text
    key = reply.json()["providers"][0]["key"]
    assert key == {"set": True, "hint": "•" * 8 + "CRET", "error": None}
    assert offline_ai.store[("reddit-miner", "api-key:openrouter")] == SECRET
    configure(client)
    for path in home.rglob("*"):
        if path.is_file():
            assert SECRET.encode() not in path.read_bytes(), path
    assert client.delete("/api/ai/key?provider=openrouter").json()["providers"][0]["key"]["set"] \
        is False
    bad = client.put("/api/ai/key", json={"provider": "nope", "key": "x"})
    assert bad.status_code == 400


def test_settings_update_and_validation(client):
    view = configure(client, budget_usd=0.25, parallel_batches=3, skip_low_value=False,
                     models={"deepseek/deepseek-v4-flash": {"json_mode": "json_object"}})
    assert view["budget_usd"] == 0.25 and view["parallel_batches"] == 3
    assert view["skip_low_value"] is False
    label = view["resolved"]["label"]
    assert label["model"] == "deepseek/deepseek-v4-flash" and label["json_mode"] == "json_object"
    view = client.put("/api/ai/settings", json={
        "provider": "deepseek", "slots": {"scan": "deepseek-chat", "vision": ""},
        "models": {"deepseek-chat": {"context_length": 64000, "input_per_m": 0.27,
                                     "output_per_m": 1.1}}}).json()
    assert view["provider"] == "deepseek" and view["resolved"]["vision"] is None
    info = view["resolved"]["synthesize"]["info"]
    assert info["context_length"] == 64000 and info["priced"] is True
    assert view["providers"][0]["slots"]["scan"] == "deepseek/deepseek-v4-flash"   # kept
    for body, words in [({"budget_usd": 0}, "budget"), ({"parallel_batches": 9}, "between 1"),
                        ({"base_url": "ftp://x"}, "https://"), ({"provider": "acme"}, "listed"),
                        ({"models": {"m": {"input_per_m": -2}}}, "negative")]:
        bad = client.put("/api/ai/settings", json=body)
        assert bad.status_code == 400 and words in bad.json()["message"], body


def test_model_list_from_openrouter(client, llm, home):
    reply = client.get("/api/ai/models").json()
    assert len(reply["models"]) == 6 and reply["stale"] is False
    haiku = next(m for m in reply["models"] if m["id"] == "anthropic/claude-haiku-5.5")
    assert haiku["vision"] and haiku["json_schema"] and haiku["priced"]
    assert client.get("/api/ai/models").json()["fetched_at"] == reply["fetched_at"]
    # once the catalog is known, a chosen model gets its prices and context from it
    view = configure(client)
    info = view["resolved"]["scan"]["info"]
    assert info["context_length"] == 1048576 and info["source"] == "catalog"
    assert view["resolved"]["scan"]["json_mode"] == "json_schema"


def test_model_list_failure_is_plain(client, llm, monkeypatch):
    import httpx
    monkeypatch.setattr(pricing, "TRANSPORT", httpx.MockTransport(
        lambda r: httpx.Response(503)))
    reply = client.get("/api/ai/models?refresh=true")
    assert reply.status_code == 502 and "type a model id by hand" in reply.json()["message"]


def test_connection_test_shows_the_reply(client, llm):
    client.put("/api/ai/key", json={"provider": "openrouter", "key": SECRET})
    configure(client)
    llm.cost = 0.000012
    llm.reply("OK")
    reply = client.post("/api/ai/test", json={"slot": "scan"})
    assert reply.status_code == 200, reply.text
    result = reply.json()
    assert result["reply"] == "OK" and result["model"] == "deepseek/deepseek-v4-flash"
    assert result["provider"] == "OpenRouter" and result["usage"]["usd"] == 0.000012
    sent = llm.requests[-1]
    assert sent["max_tokens"] == 256 and "OK" in sent["messages"][1]["content"]
    assert llm.headers_seen[-1]["authorization"] == f"Bearer {SECRET}"


def test_connection_test_errors_are_plain(client, llm):
    configure(client)
    no_key = client.post("/api/ai/test", json={})
    assert no_key.status_code == 400 and "No API key" in no_key.json()["message"]
    client.put("/api/ai/key", json={"provider": "openrouter", "key": SECRET})
    llm.reply(canned.http(401, text="User not found."))
    refused = client.post("/api/ai/test", json={})
    assert refused.status_code == 400 and "refused the API key" in refused.json()["message"]
    assert "401" in refused.json()["details"] and SECRET not in refused.text
    client.put("/api/ai/settings", json={"slots": {"scan": ""}})
    no_model = client.post("/api/ai/test", json={"slot": "vision"})
    assert no_model.status_code == 400 and "vision model" in no_model.json()["message"]


def test_cli_ai_test(home, llm):
    from reddit_miner.llm import keys
    from reddit_miner.llm import service
    service.update(home, provider="openrouter", slots={"scan": "deepseek/deepseek-v4-flash"})
    result = runner.invoke(app, ["ai", "test"])
    assert result.exit_code == 1 and "No API key is saved for OpenRouter" in result.output
    keys.set_key("openrouter", SECRET)
    llm.reply("<think>easy</think>OK")
    result = runner.invoke(app, ["ai", "test"])
    assert result.exit_code == 0, result.output
    assert "Provider: OpenRouter (https://openrouter.ai/api/v1)" in result.output
    assert "Model (scan): deepseek/deepseek-v4-flash" in result.output
    assert "Reply: 'OK'" in result.output and SECRET not in result.output
