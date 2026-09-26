"""SITES registry + resolution.

Resolution order (most specific first):
  1. ``force`` — an explicit ``--site <name>`` override.
  2. a code adapter whose ``domains`` matches the URL's netloc.
  3. a ``GenericAdapter`` built from ``profiles/<domain>.json`` if present.
  4. a bare ``GenericAdapter`` (crawl-from-URL default).
"""

from __future__ import annotations

from pathlib import Path

from ..models import SiteProfile
from ..registry import Registry
from .base import SiteAdapter
from .generic import GenericAdapter

SITES: Registry[SiteAdapter] = Registry("site adapter")


def _for_domain(domain: str) -> SiteAdapter | None:
    for name in SITES.names():
        adapter_cls = SITES[name]
        if domain in getattr(adapter_cls, "domains", ()):  # exact netloc match
            return adapter_cls()
    return None


def resolve(
    domain: str,
    *,
    profiles_dir: Path | None = None,
    force: str | None = None,
) -> SiteAdapter:
    if force:
        return SITES.create(force)

    adapter = _for_domain(domain)
    if adapter is not None:
        return adapter

    if profiles_dir is not None:
        path = profiles_dir / f"{domain}.json"
        if path.exists():
            profile = SiteProfile.model_validate_json(path.read_text(encoding="utf-8"))
            return GenericAdapter(profile)

    return GenericAdapter(None)
