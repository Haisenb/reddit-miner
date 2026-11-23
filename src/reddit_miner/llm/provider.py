"""The provider interface and the pieces every provider shares.

    complete_json(system, user, schema_model, slot) -> (validated object, Usage)

`user` is text or a list of OpenAI-style content parts (text and image_url). The structured
output ladder (json_schema -> json_object -> plain prompt with the first JSON block extracted),
reasoning stripping, pydantic validation and the single repair call live in openai_compat.py;
the helpers they need are here.
"""

from __future__ import annotations

import base64
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    usd: float | None = 0.0         # None once any call had no known price
    estimated: bool = False         # True when any number came from chars/4, not the API
    calls: int = 0
    models: list[str] = field(default_factory=list)

    def __add__(self, other: "Usage") -> "Usage":
        usd = None if self.usd is None or other.usd is None else self.usd + other.usd
        return Usage(self.input_tokens + other.input_tokens,
                     self.output_tokens + other.output_tokens, usd,
                     self.estimated or other.estimated, self.calls + other.calls,
                     sorted(set(self.models) | set(other.models)))

    def view(self) -> dict:
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "usd": None if self.usd is None else round(self.usd, 6),
                "estimated": self.estimated, "calls": self.calls, "models": self.models}


class LLMError(Exception):
    """A plain-language problem with the AI provider, plus technical details.

    kind: config | auth | credits | model | rate_limit | network | server | bad_output
    """

    def __init__(self, message: str, details: str | None = None, kind: str = "server",
                 usage: Usage | None = None):
        super().__init__(message)
        self.message, self.details, self.kind = message, details, kind
        self.usage = usage or Usage()


class StructuredOutputError(LLMError):
    """The model's reply did not match the schema, even after one repair call."""

    def __init__(self, message: str, details: str | None = None, usage: Usage | None = None):
        super().__init__(message, details, "bad_output", usage)


class Provider:
    """Interface. `name` is shown to the user (for example "OpenRouter")."""

    name = "provider"

    def model_for(self, slot: str) -> str | None:
        raise NotImplementedError

    def complete_json(self, system: str, user: str | list[dict], schema_model: type[BaseModel],
                      slot: str, max_tokens: int | None = None) -> tuple[BaseModel, Usage]:
        raise NotImplementedError

    def complete_text(self, system: str, user: str | list[dict], slot: str,
                      max_tokens: int | None = None) -> tuple[str, Usage]:
        raise NotImplementedError


# ---- shared helpers --------------------------------------------------------------------------

_THINK = re.compile(r"<(think|thinking|reasoning)>.*?</\1>", re.IGNORECASE | re.DOTALL)
_OPEN_THINK = re.compile(r"^\s*<(think|thinking|reasoning)>.*", re.IGNORECASE | re.DOTALL)


def strip_reasoning(text: str | None) -> str:
    """Remove <think>...</think> blocks. A reasoning block that never closes (the model ran out
    of room while thinking) is all reasoning, so nothing of it is used."""
    text = _THINK.sub("", text or "")
    if _OPEN_THINK.match(text):
        return ""
    return text.strip()


def extract_json(text: str) -> object:
    """The first JSON object or array in the text: code fences and chatter around it are
    ignored. Raises ValueError when there is none."""
    text = strip_reasoning(text)
    try:
        return json.loads(text)
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    for match in re.finditer(r"[\[{]", text):
        try:
            value, _ = decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        if isinstance(value, (dict, list)):
            return value
    raise ValueError("no JSON object found in the reply")


def schema_instruction(schema_model: type[BaseModel]) -> str:
    schema = json.dumps(schema_model.model_json_schema(), ensure_ascii=False)
    return ("Reply with one JSON object and nothing else: no explanation, no code fence. "
            f"It must match this JSON schema:\n{schema}")


def text_of(user: str | list[dict]) -> str:
    """The text in a message, for token estimates."""
    if isinstance(user, str):
        return user
    return "\n".join(p.get("text", "") for p in user if p.get("type") == "text")


def image_count(user: str | list[dict]) -> int:
    return 0 if isinstance(user, str) else sum(1 for p in user if p.get("type") == "image_url")


def image_part(data: bytes | Path, mime: str = "image/png") -> dict:
    """An OpenAI-compatible image content part with the image inline as base64."""
    raw = Path(data).read_bytes() if isinstance(data, Path) else data
    encoded = base64.b64encode(raw).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}}


def text_part(text: str) -> dict:
    return {"type": "text", "text": text}
