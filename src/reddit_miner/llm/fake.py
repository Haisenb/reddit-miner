"""A fake AI provider for tests: the real OpenAICompatibleProvider, talking to an in-process
fake of the chat completions API, so the whole path (ladder, reasoning stripping, validation,
repair, retries, usage) is exercised without any network.

    server = FakeLLMServer()
    server.reply(canned.good({"answer": "OK"}))        # queue replies in order
    provider = FakeProvider(server)
    obj, usage = provider.complete_json(system, user, Schema, "scan")

Canned replies cover the cases the pipeline must survive: good, malformed, repairable,
reasoning-wrapped, wrong comment id and fake quote.
"""

from __future__ import annotations

import copy
import json
from typing import Callable

import httpx

from .openai_compat import OpenAICompatibleProvider
from .pricing import ModelInfo

FAKE_BASE_URL = "https://fake-llm.test/v1"
FAKE_MODEL = "fake/model-1"


class FakeLLMServer:
    """Answers POST /chat/completions from a queue, and GET /models from a list.

    A queued item is a reply text, an httpx.Response (e.g. a 429), or a callable taking the
    request body and returning either. When the queue is empty `default` answers.
    """

    def __init__(self, default: str | Callable | None = None):
        self.queue: list = []
        self.default = default
        self.requests: list[dict] = []
        self.reject_formats: set[str] = set()      # response_format types answered with 400
        self.usage = True                          # include a usage block in replies
        self.cost: float | None = None             # usage.cost, like OpenRouter
        self.catalog: list[dict] = []
        self.headers_seen: list[dict] = []

    def reply(self, *items) -> "FakeLLMServer":
        self.queue.extend(items)
        return self

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.headers_seen.append(dict(request.headers))
        if request.method == "GET" and request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": self.catalog})
        body = json.loads(request.content or b"{}")
        self.requests.append(body)
        kind = (body.get("response_format") or {}).get("type")
        if kind in self.reject_formats:
            return httpx.Response(400, json={"error": {
                "message": f"response_format {kind} is not supported by this model"}})
        item = self.queue.pop(0) if self.queue else self.default
        if callable(item):
            item = item(body)
        if isinstance(item, httpx.Response):
            return item
        if item is None:
            raise AssertionError("FakeLLMServer has no reply queued")
        text = str(item)
        prompt = sum(len(json.dumps(m.get("content"))) for m in body.get("messages", []))
        payload: dict = {"id": "fake", "model": body.get("model"), "choices": [{
            "index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": text}}]}
        if self.usage:
            payload["usage"] = {"prompt_tokens": prompt // 4, "completion_tokens": len(text) // 4,
                                "total_tokens": prompt // 4 + len(text) // 4}
            if self.cost is not None:
                payload["usage"]["cost"] = self.cost
        return httpx.Response(200, json=payload)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


class FakeProvider(OpenAICompatibleProvider):
    """The real provider pointed at a FakeLLMServer. Prices: $1 in / $2 out per million."""

    def __init__(self, server: FakeLLMServer | None = None, *, json_mode: str = "json_schema",
                 slots: dict[str, str | None] | None = None, provider_id: str = "openrouter",
                 api_key: str | None = "sk-fake-key-1234"):
        self.server = server or FakeLLMServer()
        slots = slots or {"scan": FAKE_MODEL, "label": FAKE_MODEL, "synthesize": FAKE_MODEL,
                          "vision": None}
        models = {m: ModelInfo(id=m, context_length=32000, input_per_m=1.0, output_per_m=2.0)
                  for m in set(slots.values()) if m}
        super().__init__(provider_id=provider_id, base_url=FAKE_BASE_URL, api_key=api_key,
                         slots=slots, models=models, json_modes={m: json_mode for m in models},
                         transport=self.server.transport())


class canned:
    """Ready-made reply texts."""

    @staticmethod
    def good(obj: dict) -> str:
        return json.dumps(obj, ensure_ascii=False)

    @staticmethod
    def malformed() -> str:
        return "Sure! Here is what I found: the stack {is mostly fine, honestly"

    @staticmethod
    def repairable(obj: dict, drop: str) -> list[str]:
        """First a reply missing a required field, then the good one (for the repair call)."""
        broken = {k: v for k, v in obj.items() if k != drop}
        return [json.dumps(broken), json.dumps(obj)]

    @staticmethod
    def with_reasoning(obj: dict) -> str:
        return ("<think>The user wants JSON. Let me think about {braces} first...</think>\n"
                "Here you go:\n```json\n" + json.dumps(obj) + "\n```\nHope that helps!")

    @staticmethod
    def wrong_id(obj: dict, unknown: str = "c99999") -> str:
        """A label for a comment id that was never sent."""
        bad = copy.deepcopy(obj)
        bad["labels"][0]["cid"] = unknown
        return json.dumps(bad)

    @staticmethod
    def fake_quote(obj: dict, quote: str = "this sentence was never written by anyone") -> str:
        """A quote that is not in the comment's text."""
        bad = copy.deepcopy(obj)
        bad["labels"][0]["quote"] = quote
        return json.dumps(bad)

    @staticmethod
    def http(status: int, retry_after: str | None = None, text: str = "") -> httpx.Response:
        headers = {"retry-after": retry_after} if retry_after else {}
        return httpx.Response(status, headers=headers, json={"error": {"message": text or
                                                                       f"HTTP {status}"}})
