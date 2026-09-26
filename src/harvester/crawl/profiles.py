"""Site profiles — "one module per website", cached under ``profiles/<domain>.json``.

A profile is what we've learned about a site: how its search URL is shaped and a
reusable Crawl4AI CSS schema for pulling media/records out of its pages. It's
generated once (an LLM inspects a sample page) and then reused for free — the
core efficiency idea behind the whole framework. A hand-written profile is the
same JSON with ``source="handwritten"`` and always wins over regenerating.
"""

from __future__ import annotations

import json
from pathlib import Path

from crawl4ai import JsonCssExtractionStrategy

from ..llm.base import LLMProvider
from ..models import SiteProfile


def profile_path(profiles_dir: Path, domain: str) -> Path:
    return profiles_dir / f"{domain}.json"


def load_profile(profiles_dir: Path, domain: str) -> SiteProfile | None:
    path = profile_path(profiles_dir, domain)
    if not path.exists():
        return None
    return SiteProfile.model_validate_json(path.read_text(encoding="utf-8"))


def save_profile(profiles_dir: Path, profile: SiteProfile) -> Path:
    profiles_dir.mkdir(parents=True, exist_ok=True)
    path = profile_path(profiles_dir, profile.domain)
    path.write_text(profile.model_dump_json(indent=2), encoding="utf-8")
    return path


async def generate_media_schema(
    html: str,
    llm: LLMProvider,
    *,
    query: str = "media items with their image/video URL, title, and description",
) -> dict | None:
    """One-time LLM call → a reusable CSS schema for this site's media grid.

    Delegates to Crawl4AI's ``generate_schema``, which analyses the HTML,
    proposes selectors, and self-validates them. Returns ``None`` (rather than
    raising) if generation fails, so profile creation degrades gracefully.
    """
    try:
        return JsonCssExtractionStrategy.generate_schema(
            html=html,
            schema_type="CSS",
            query=f"Extract {query}",
            llm_config=llm.crawl4ai_config(),
        )
    except Exception:  # noqa: BLE001 - schema generation is best-effort
        return None
