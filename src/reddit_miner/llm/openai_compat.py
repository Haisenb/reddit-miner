"""One provider for every OpenAI-compatible chat API: OpenRouter, DeepSeek, Gemini and any
custom base URL (Ollama, LM Studio).

Structured output ladder, per model:
  1. response_format json_schema, if the model supports it;
  2. else response_format json_object;
  3. else a plain prompt, and the first JSON block of the reply is used.
If the API rejects a response_format (HTTP 400/422), the next rung is tried and remembered.
Every reply is stripped of reasoning, parsed and validated with pydantic; one repair call that
quotes the validation error is made when that fails.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import httpx
from pydantic import BaseModel, ValidationError

from .. import __version__
from . import keys
from . import settings as ai_settings
from .presets import PRESETS, label
from .pricing import ModelInfo, est_tokens
from .provider import (LLMError, Provider, StructuredOutputError, Usage, extract_json,
                       image_count, schema_instruction, strip_reasoning, text_of)

# Tests replace this with an httpx.MockTransport so the suite never touches the network.
TRANSPORT: httpx.BaseTransport | None = None

LADDER = ("json_schema", "json_object", "prompt")
MAX_RETRIES = 4
MAX_BACKOFF = 60.0
DEFAULT_MAX_TOKENS = 4096


def _sleep(seconds: float) -> None:
    if seconds > 0:
        time.sleep(seconds)


class OpenAICompatibleProvider(Provider):
    def __init__(self, *, provider_id: str, base_url: str, api_key: str | None,
                 slots: dict[str, str | None], models: dict[str, ModelInfo],
                 json_modes: dict[str, str], timeout: float = 180.0,
                 transport: httpx.BaseTransport | None = None):
        self.provider_id = provider_id
        self.name = label(provider_id)
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.slots = slots
        self.models = models            # model id -> ModelInfo (prices for cost)
        self.json_modes = dict(json_modes)
        self._lock = threading.Lock()
        headers = {"User-Agent": f"reddit-miner/{__version__}", "Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if provider_id == "openrouter":
            headers["X-Title"] = "reddit-miner"
        self._http = httpx.Client(timeout=timeout, headers=headers,
                                  transport=transport or TRANSPORT)

    # -- setup -----------------------------------------------------------------------------

    @classmethod
    def from_settings(cls, home: Path, provider_id: str | None = None,
                      **overrides) -> "OpenAICompatibleProvider":
        settings = ai_settings.load(home)
        pid = provider_id or settings.provider
        if provider_id:
            settings.provider = pid
        active = settings.providers[pid]
        slots = {s: settings.model_for(s) for s in ("scan", "label", "synthesize", "vision")}
        model_ids = {m for m in slots.values() if m}
        return cls(provider_id=pid, base_url=active.base_url, api_key=keys.get_key(pid),
                   slots=slots,
                   models={m: ai_settings.model_info(home, settings, m, pid) for m in model_ids},
                   json_modes={m: ai_settings.json_mode_for(home, settings, m, pid)
                               for m in model_ids}, **overrides)

    def close(self) -> None:
        self._http.close()

    def model_for(self, slot: str) -> str | None:
        return self.slots.get(slot)

    def _model(self, slot: str) -> str:
        model = self.model_for(slot)
        if not model:
            what = "vision model" if slot == "vision" else "model"
            raise LLMError(f"No {what} is chosen for {self.name}. Choose one in Settings, "
                           "AI provider.", f"slot {slot} is empty", "config")
        return model

    # -- one HTTP call ---------------------------------------------------------------------

    def _post(self, body: dict) -> dict:
        """POST /chat/completions with retries for 429, 5xx and network errors."""
        if not self.api_key and self.provider_id != "custom":
            raise LLMError(f"No API key is saved for {self.name}. Add it in Settings, "
                           "AI provider.", None, "config")
        last = "unknown error"
        for attempt in range(MAX_RETRIES + 1):
            try:
                reply = self._http.post(self.base_url + "/chat/completions", json=body)
            except httpx.TransportError as exc:
                last = f"{exc.__class__.__name__}: {exc}"
                if attempt < MAX_RETRIES:
                    _sleep(min(2.0 ** attempt, MAX_BACKOFF))
                    continue
                raise LLMError(f"{self.name} could not be reached. Check the internet "
                               "connection and the base URL.", last, "network") from None
            if reply.status_code == 429 or reply.status_code >= 500:
                last = f"HTTP {reply.status_code}: {reply.text[:300]}"
                if attempt < MAX_RETRIES:
                    wait = reply.headers.get("retry-after", "")
                    _sleep(min(float(wait), MAX_BACKOFF) if wait.replace(".", "", 1).isdigit()
                           else min(2.0 ** (attempt + 1), MAX_BACKOFF))
                    continue
                if reply.status_code == 429:
                    raise LLMError(f"{self.name} keeps saying it is too busy (rate limited). "
                                   "Wait a minute, or lower the number of parallel batches.",
                                   last, "rate_limit")
                raise LLMError(f"{self.name} had a server problem. Try again later.", last,
                               "server")
            if reply.status_code >= 400:
                raise self._http_error(reply, body)
            try:
                payload = reply.json()
            except ValueError:
                raise LLMError(f"{self.name} sent an answer that is not JSON.",
                               reply.text[:500], "server") from None
            if isinstance(payload, dict) and payload.get("error"):
                raise LLMError(f"{self.name} reported an error.",
                               json.dumps(payload["error"])[:500], "server")
            return payload
        raise LLMError(f"{self.name} did not answer.", last, "server")

    def _http_error(self, reply: httpx.Response, body: dict) -> LLMError:
        status, text = reply.status_code, reply.text[:500]
        details = f"HTTP {status}: {text}"
        if status in (401, 403):
            return LLMError(f"{self.name} refused the API key. Check it in Settings, "
                            "AI provider.", details, "auth")
        if status == 402:
            return LLMError(f"Your {self.name} account has no credit left for this request.",
                            details, "credits")
        low = text.lower()
        if status == 404 or "model" in low and any(w in low for w in (
                "not found", "invalid", "not a valid", "does not exist", "unknown")):
            return LLMError(f"{self.name} does not know the model \"{body.get('model')}\". "
                            "Check the model id in Settings.", details, "model")
        return LLMError(f"{self.name} rejected the request.", details, "server")

    def _usage(self, payload: dict, model: str, sent_text: str, images: int,
               reply_text: str) -> Usage:
        raw = payload.get("usage") or {}
        info = self.models.get(model) or ModelInfo(id=model)
        if raw.get("prompt_tokens") is not None:
            tin, tout = int(raw.get("prompt_tokens") or 0), int(raw.get("completion_tokens") or 0)
            estimated = False
        else:
            tin = est_tokens(sent_text) + images * 1500
            tout = est_tokens(reply_text)
            estimated = True
        usd = raw.get("cost")
        if isinstance(usd, (int, float)):
            usd = float(usd)
        else:
            usd = info.cost(tin, tout)
        return Usage(tin, tout, usd, estimated, 1, [model])

    def _chat(self, model: str, messages: list[dict], mode: str, schema_model, max_tokens):
        body: dict = {"model": model, "messages": messages, "temperature": 0.2,
                      "max_tokens": max_tokens or DEFAULT_MAX_TOKENS}
        if self.provider_id == "openrouter":
            body["usage"] = {"include": True}
        body.update(PRESETS.get(self.provider_id, {}).get("extra_body") or {})
        if mode == "json_schema":
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": schema_model.__name__, "schema": schema_model.model_json_schema(),
                "strict": False}}
        elif mode == "json_object":
            body["response_format"] = {"type": "json_object"}
        payload = self._post(body)
        choice = ((payload.get("choices") or [{}])[0]) or {}
        message = choice.get("message") or {}
        content = message.get("content")
        if isinstance(content, list):   # some servers send content parts back
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        text = strip_reasoning(content or "")
        sent = "\n".join(text_of(m["content"]) for m in messages)
        images = sum(image_count(m["content"]) for m in messages)
        return text, self._usage(payload, model, sent, images, text), choice.get("finish_reason")

    # -- public API ------------------------------------------------------------------------

    def complete_text(self, system: str, user: str | list[dict], slot: str,
                      max_tokens: int | None = None) -> tuple[str, Usage]:
        model = self._model(slot)
        text, usage, _ = self._chat(model, [{"role": "system", "content": system},
                                            {"role": "user", "content": user}],
                                    "prompt", None, max_tokens)
        return text, usage

    def complete_json(self, system: str, user: str | list[dict], schema_model: type[BaseModel],
                      slot: str, max_tokens: int | None = None) -> tuple[BaseModel, Usage]:
        model = self._model(slot)
        messages = [{"role": "system", "content": system + "\n\n" + schema_instruction(
            schema_model)}, {"role": "user", "content": user}]
        usage = Usage()
        with self._lock:
            mode = self.json_modes.get(model, "json_object")
        text = ""
        while True:
            try:
                text, call_usage, finish = self._chat(model, messages, mode, schema_model,
                                                      max_tokens)
                usage = usage + call_usage
                break
            except LLMError as exc:
                rung = LADDER.index(mode) if mode in LADDER else len(LADDER) - 1
                details = (exc.details or "").lower()
                rejected = exc.kind == "server" and details.startswith(("http 400", "http 422")) \
                    and any(w in details for w in ("response_format", "json", "schema",
                                                   "structured"))
                if rejected and rung < len(LADDER) - 1:
                    mode = LADDER[rung + 1]          # this model does not take that format
                    with self._lock:
                        self.json_modes[model] = mode
                    continue
                exc.usage = usage + exc.usage
                raise

        problem = self._check(text, schema_model)
        if not isinstance(problem, str):
            return problem, usage
        # one repair call that quotes the problem
        repair = messages + [
            {"role": "assistant", "content": text or "(empty reply)"},
            {"role": "user", "content": "Your reply could not be used: " + problem +
             "\nReply again with only the corrected JSON object, matching the schema."}]
        try:
            text2, call_usage, _ = self._chat(model, repair, mode, schema_model, max_tokens)
        except LLMError as exc:
            exc.usage = usage + exc.usage
            raise
        usage = usage + call_usage
        fixed = self._check(text2, schema_model)
        if not isinstance(fixed, str):
            return fixed, usage
        cut = " The reply was cut off: raise the output limit or use a model with more room." \
            if finish == "length" else ""
        raise StructuredOutputError(
            f"The model's answer did not have the required shape, even after one retry.{cut}",
            f"first problem: {problem}\nafter repair: {fixed}\nlast reply: {text2[:500]}",
            usage)

    @staticmethod
    def _check(text: str, schema_model: type[BaseModel]) -> BaseModel | str:
        """The validated object, or a short description of what is wrong."""
        if not text.strip():
            return "the reply was empty."
        try:
            value = extract_json(text)
        except ValueError:
            return "the reply was not valid JSON."
        try:
            return schema_model.model_validate(value)
        except ValidationError as exc:
            errors = "; ".join(f"{'.'.join(str(p) for p in e['loc']) or '(root)'}: {e['msg']}"
                               for e in exc.errors()[:10])
            return f"it did not match the schema ({errors})."
