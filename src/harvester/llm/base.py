"""The provider contract every LLM backend implements.

A provider is one class exposing three things: text completion, vision
completion, and a ``crawl4ai_config`` so Crawl4AI's own strategies
(``LLMExtractionStrategy``, ``generate_schema``) can share the same credentials.
The ``NullProvider`` is the zero-API-key default: it exists so tasks can always
call ``ctx.llm`` and get a clear error only if they actually need an LLM.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from crawl4ai import LLMConfig


@runtime_checkable
class LLMProvider(Protocol):
    name: str
    model: str

    async def complete(
        self, prompt: str, *, schema: dict[str, Any] | None = None, system: str | None = None
    ) -> str:
        """Return a text (or JSON, when ``schema`` is given) completion."""

    async def complete_vision(
        self, prompt: str, image_b64: str, *, schema: dict[str, Any] | None = None
    ) -> str:
        """Analyse a base64 image and return text/JSON."""

    def crawl4ai_config(self) -> LLMConfig:
        """Credentials/config for Crawl4AI's own LLM strategies."""

    @property
    def available(self) -> bool:
        """Whether this provider can actually make calls."""


class NullProvider:
    """No LLM. Present so ``ctx.llm`` is always non-None; fails loudly if used."""

    name = "none"
    model = ""
    available = False

    def _fail(self) -> None:
        raise RuntimeError(
            "This task needs an LLM but provider is 'none'. "
            "Pass --provider ollama|gemini|<litellm-string> (and a key if required)."
        )

    async def complete(self, prompt: str, **_: Any) -> str:  # noqa: D102
        self._fail()
        return ""

    async def complete_vision(self, prompt: str, image_b64: str, **_: Any) -> str:  # noqa: D102
        self._fail()
        return ""

    def crawl4ai_config(self) -> LLMConfig:  # noqa: D102
        self._fail()
        raise AssertionError  # unreachable


def extract_json(text: str) -> str:
    """Best-effort unwrap of a JSON object from a model's chatty reply.

    Ported verbatim in spirit from the original main.py: strips ```json fences
    and slices to the outermost braces.
    """
    cleaned = text.strip().removeprefix("```json").removeprefix("```").strip()
    cleaned = cleaned.removesuffix("```").strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    return cleaned[start : end + 1] if start >= 0 and end > start else cleaned
