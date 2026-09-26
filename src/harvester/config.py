"""Settings and spec resolution — the ``defaults < profile < task.json`` layering.

``Settings`` holds process-wide defaults sourced from the environment (never
secrets in specs). ``resolve_spec`` merges a partial user spec on top of those
defaults and, optionally, a ``SiteProfile``, producing the fully-populated
``TaskSpec`` that gets written to ``runs/<id>/task.json``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from .models import SiteProfile, TaskSpec

# Provider -> default model when the user does not name one. Mirrors the sibling
# project's provider matrix (free `ollama`, paid `gemini`).
DEFAULT_MODELS = {
    "ollama": "llama3.2",
    "gemini": "gemini-flash-latest",
}
DEFAULT_VISION_MODELS = {
    "ollama": "gemma4",
    "gemini": "gemini-flash-latest",
}


@dataclass
class Settings:
    """Environment-derived defaults. Load once per process via ``Settings.load``."""

    provider: str = "none"
    model: str | None = None
    match: str = "keyword"

    runs_dir: Path = field(default_factory=lambda: Path("runs"))
    profiles_dir: Path = field(default_factory=lambda: Path("profiles"))

    # Provider connection details (secrets live only here, from the env).
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_api_key: str | None = None
    llm_api_token: str | None = None
    llm_base_url: str | None = None

    # Network robustness + politeness.
    retries: int = 3  # attempts for transient crawl/download failures
    retry_backoff: float = 1.5  # exponential base: sleeps backoff**attempt seconds
    http_timeout: int = 60  # seconds for byte fetches
    download_timeout: int = 180  # seconds for (possibly large) media downloads
    download_concurrency: int = 4  # parallel downloads
    rate_limit_delay: float = 0.0  # min seconds between requests to the same host

    @classmethod
    def load(cls) -> "Settings":
        load_dotenv()
        return cls(
            provider=os.getenv("LLM_PROVIDER", "none"),
            model=os.getenv("LLM_MODEL"),
            match=os.getenv("HARVEST_MATCH", "keyword"),
            runs_dir=Path(os.getenv("HARVEST_RUNS_DIR", "runs")),
            profiles_dir=Path(os.getenv("HARVEST_PROFILES_DIR", "profiles")),
            ollama_base_url=os.getenv("OLLAMA_API_BASE", "http://127.0.0.1:11434"),
            ollama_api_key=os.getenv("OLLAMA_API_KEY"),
            llm_api_token=os.getenv("LLM_API_TOKEN") or os.getenv("GEMINI_API_KEY"),
            llm_base_url=os.getenv("LLM_BASE_URL"),
            retries=int(os.getenv("HARVEST_RETRIES", "3")),
            retry_backoff=float(os.getenv("HARVEST_RETRY_BACKOFF", "1.5")),
            http_timeout=int(os.getenv("HARVEST_HTTP_TIMEOUT", "60")),
            download_timeout=int(os.getenv("HARVEST_DOWNLOAD_TIMEOUT", "180")),
            download_concurrency=int(os.getenv("HARVEST_DOWNLOAD_CONCURRENCY", "4")),
            rate_limit_delay=float(os.getenv("HARVEST_RATE_LIMIT_DELAY", "0")),
        )

    def default_model(self, provider: str, *, vision: bool = False) -> str | None:
        """Resolve the model for a provider, honouring per-provider env overrides."""
        table = DEFAULT_VISION_MODELS if vision else DEFAULT_MODELS
        env_name = f"{provider.upper()}_{'VISION_' if vision else ''}MODEL"
        return os.getenv(env_name) or table.get(provider) or self.model


def resolve_spec(
    partial: dict[str, Any],
    settings: Settings,
    profile: SiteProfile | None = None,
) -> TaskSpec:
    """Merge ``settings`` defaults < ``profile`` hints < user ``partial`` -> TaskSpec.

    Only keys the user actually set win over defaults; ``None`` values in the
    partial are dropped so they don't clobber a lower layer.
    """
    merged: dict[str, Any] = {
        "provider": settings.provider,
        "model": settings.model,
        "match": settings.match,
    }
    if profile and profile.search_url_template:
        # A known site can influence discovery defaults later; kept in options
        # so tasks can read it without a schema change.
        merged.setdefault("options", {})["search_url_template"] = profile.search_url_template

    for key, value in partial.items():
        if value is not None:
            merged[key] = value

    if not merged.get("model"):
        merged["model"] = settings.default_model(merged.get("provider", "none"))

    return TaskSpec(**merged)
