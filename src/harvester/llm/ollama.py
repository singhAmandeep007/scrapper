"""OllamaProvider — talks to a local (or cloud) Ollama daemon directly.

Ported from the original main.py ``ollama_chat`` / ``validate_ollama_vision_model``.
We hit Ollama's native ``/api/chat`` rather than routing through LiteLLM because
it gives us Ollama's structured-output ``format`` field and clean vision support.
As the sibling CLAUDE.md warns: the local daemon uses ``-cloud``-suffixed model
names and no key; ``https://ollama.com`` uses un-suffixed names and OLLAMA_API_KEY.
"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request
from typing import Any

from crawl4ai import LLMConfig

from ..config import Settings
from .base import extract_json
from .registry import PROVIDERS


@PROVIDERS.register("ollama")
class OllamaProvider:
    name = "ollama"
    available = True

    def __init__(self, model: str | None, settings: Settings) -> None:
        self.model = model or "llama3.2"
        self._settings = settings
        self._base_url = self._resolve_endpoint(settings)
        self._api_key = settings.ollama_api_key

    @staticmethod
    def _resolve_endpoint(settings: Settings) -> str:
        configured = settings.ollama_base_url
        if configured:
            return configured.rstrip("/")
        if settings.ollama_api_key:
            return "https://ollama.com"
        return "http://127.0.0.1:11434"

    async def complete(
        self, prompt: str, *, schema: dict[str, Any] | None = None, system: str | None = None
    ) -> str:
        return await self._chat(prompt, schema=schema, system=system)

    async def complete_vision(
        self, prompt: str, image_b64: str, *, schema: dict[str, Any] | None = None
    ) -> str:
        return await self._chat(prompt, schema=schema, image=image_b64)

    async def _chat(
        self,
        prompt: str,
        *,
        schema: dict[str, Any] | None = None,
        system: str | None = None,
        image: str | None = None,
    ) -> str:
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        elif schema:
            messages.append(
                {
                    "role": "system",
                    "content": (
                        "Respond with ONLY one valid JSON object, no markdown, "
                        f"matching this JSON Schema: {json.dumps(schema)}"
                    ),
                }
            )
        user_message: dict[str, Any] = {"role": "user", "content": prompt}
        if image:
            user_message["images"] = [image.removeprefix("data:image/png;base64,")]
        messages.append(user_message)

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": 0},
        }
        if schema:
            payload["format"] = schema

        result = await asyncio.to_thread(self._post, "/api/chat", payload)
        if result.get("error"):
            raise RuntimeError(f"Ollama: {result['error']}")
        content = result.get("message", {}).get("content", "")
        if not content:
            raise RuntimeError("Ollama returned an empty response")
        return extract_json(content) if schema else content

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        request = urllib.request.Request(
            f"{self._base_url}{path}",
            data=json.dumps(payload).encode(),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            body = error.read().decode(errors="replace")
            raise RuntimeError(f"Ollama HTTP {error.code}: {body}") from error

    def crawl4ai_config(self) -> LLMConfig:
        # Crawl4AI routes ollama through LiteLLM, which wants the ollama/ prefix.
        provider = self.model if "/" in self.model else f"ollama/{self.model}"
        return LLMConfig(provider=provider, api_token=None, base_url=self._base_url)

    async def validate_vision(self) -> None:
        """Raise a helpful error if the selected model can't do vision."""

        def show() -> dict[str, Any]:
            request = urllib.request.Request(
                f"{self._base_url}/api/show",
                data=json.dumps({"name": self.model}).encode(),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                return json.loads(response.read())

        try:
            info = await asyncio.to_thread(show)
        except (OSError, urllib.error.URLError) as error:
            raise RuntimeError(
                f"Could not inspect Ollama at {self._base_url}. Is `ollama serve` running?"
            ) from error
        if "vision" not in info.get("capabilities", []):
            raise ValueError(
                f"Ollama model {self.model!r} does not support vision. "
                "Use a multimodal model such as gemma4:31b-cloud."
            )
