"""GenericAdapter — the data-driven fallback backed by a JSON SiteProfile.

When no code adapter is registered for a domain, this wraps the optional
``profiles/<domain>.json`` (a hand-written or LLM-generated ``SiteProfile``). It
reproduces the pre-adapter behaviour, so simple sites (e.g. Pexels, which just
needs a search-URL template + scan) stay pure JSON — no code required. Sites with
real quirks get a code adapter instead.
"""

from __future__ import annotations

from urllib.parse import quote

from ..models import SiteProfile
from .base import SiteAdapter


class GenericAdapter(SiteAdapter):
    name = "generic"

    def __init__(self, profile: SiteProfile | None = None) -> None:
        self.profile = profile
        if profile:
            self.note = profile.notes or ""
            self.default_kind = profile.default_kind
            # A profile may opt into scrolling via its pagination hint.
            self.needs_scan = bool((profile.pagination or {}).get("needs_scan"))

    def search_urls(
        self, query: str, *, url: str, pages: int = 1, options: dict | None = None
    ) -> list[str]:
        template = self.profile.search_url_template if self.profile else None
        if not template or not query:
            return [url]
        return [
            template.replace("{query}", quote(query)).replace("{page}", str(p))
            for p in range(1, pages + 1)
        ]
