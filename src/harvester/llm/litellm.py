"""LiteLLMProvider — Gemini and any other LiteLLM-supported backend.

Ported from the original main.py ``llm_config`` / ``vision_extract``. One class
covers every cloud provider because LiteLLM normalises them behind a
``provider/model`` string. Gemini is the common case, so it gets a friendly
default and a clear missing-key error.
"""

from __future__ import annotations

import json
from typing import Any

from crawl4ai import LLMConfig

from ..config import Settings
from .base import extract_json
from .registry import PROVIDERS


@PROVIDERS.register("gemini")
@PROVIDERS.register("litellm")
class LiteLLMProvider:
    available = True

    def __init__(
        self, model: str | None, settings: Settings, provider: str = "gemini"
    ) -> None:
        self.name = provider
        self.model = model or "gemini-flash-latest"
        self._settings = settings
        self._api_token = settings.llm_api_token
        self._base_url = settings.llm_base_url
        if provider == "gemini" and not self._api_token:
            raise ValueError("Gemini requires GEMINI_API_KEY (or LLM_API_TOKEN / --api-token)")

    def _provider_string(self) -> str:
        return self.model if "/" in self.model else f"{self.name}/{self.model}"

    async def complete(
        self, prompt: str, *, schema: dict[str, Any] | None = None, system: str | None = None
    ) -> str:
        content: list[dict[str, Any]] | str
        instruction = prompt
        if schema:
            instruction = f"{prompt}\n\nReturn ONLY valid JSON matching: {json.dumps(schema)}"
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": instruction})
        text = await self._acompletion(messages)
        return extract_json(text) if schema else text

    async def complete_vision(
        self, prompt: str, image_b64: str, *, schema: dict[str, Any] | None = None
    ) -> str:
        image_url = image_b64 if image_b64.startswith("data:") else f"data:image/png;base64,{image_b64}"
        instruction = prompt
        if schema:
            instruction = f"{prompt}\n\nReturn ONLY valid JSON matching: {json.dumps(schema)}"
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": instruction},
                    {"type": "image_url", "image_url": {"url": image_url}},
                ],
            }
        ]
        text = await self._acompletion(messages, max_tokens=1200)
        return extract_json(text) if schema else text

    async def _acompletion(self, messages: list[dict[str, Any]], max_tokens: int = 1500) -> str:
        from litellm import acompletion

        response = await acompletion(
            model=self._provider_string(),
            api_key=self._api_token,
            api_base=self._base_url,
            messages=messages,
            temperature=0,
            max_tokens=max_tokens,
        )
        return response.choices[0].message.content or ""

    def crawl4ai_config(self) -> LLMConfig:
        return LLMConfig(
            provider=self._provider_string(),
            api_token=self._api_token,
            base_url=self._base_url,
        )
