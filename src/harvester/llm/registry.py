"""PROVIDERS registry + ``resolve`` — turn a provider string into a live provider.

``resolve`` understands three forms, matching the original CLI:
  * ``none``                     -> NullProvider (no LLM)
  * ``ollama`` / ``gemini``      -> the named provider with a sensible default model
  * ``openai/gpt-4o-mini`` etc.  -> any LiteLLM "provider/model" string
"""

from __future__ import annotations

from ..config import Settings
from ..registry import Registry
from .base import LLMProvider, NullProvider

PROVIDERS: Registry[LLMProvider] = Registry("llm provider")


def resolve(
    provider: str,
    model: str | None,
    settings: Settings,
    *,
    vision: bool = False,
) -> LLMProvider:
    if provider in ("none", "", None):
        return NullProvider()

    # A bare "provider/model" LiteLLM string routes to the litellm backend.
    if provider not in PROVIDERS and "/" in provider:
        provider_name, model_name = provider.split("/", 1)
        return PROVIDERS.create(
            "litellm", provider=provider_name, model=model or model_name, settings=settings
        )

    selected_model = model or settings.default_model(provider, vision=vision)
    return PROVIDERS.create(provider, model=selected_model, settings=settings)
