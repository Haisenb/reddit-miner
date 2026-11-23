"""Thread mode's AI layer: one OpenAI-compatible provider with presets, API keys in the
operating system's credential store, model prices, and structured output that also works on
weak models. Nothing here is used by subreddit mode."""

from .provider import LLMError, Provider, StructuredOutputError, Usage   # noqa: F401
