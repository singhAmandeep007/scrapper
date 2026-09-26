"""BasedLabs adapter — public /explore feed of AI-generated video & images.

BasedLabs has an anonymous community feed at ``/explore`` serving media from
``cdn.basedlabs.ai`` (both ``.mp4`` and images). It's a script-heavy SPA (some
routes trip anti-bot detection), so we full-page-scan to let the feed render.
There's no reliable public text search, so ``--query`` acts as a keyword/order
filter over the feed rather than a server-side search.
"""

from __future__ import annotations

from .base import SiteAdapter
from .registry import SITES


@SITES.register("basedlabs")
class BasedLabsAdapter(SiteAdapter):
    name = "basedlabs"
    domains = ("www.basedlabs.ai", "basedlabs.ai", "app.basedlabs.ai")
    default_kind = "video"
    needs_scan = True
    note = "Public /explore feed (video+image) on cdn.basedlabs.ai. Script-heavy SPA; no server search, so --query filters the feed (use --match order for 'first N')."

    def search_urls(
        self, query: str, *, url: str, pages: int = 1, options: dict | None = None
    ) -> list[str]:
        # Prefer the explore feed; fall back to whatever URL was given.
        if url.rstrip("/").endswith("basedlabs.ai"):
            return ["https://www.basedlabs.ai/explore"]
        return [url]
