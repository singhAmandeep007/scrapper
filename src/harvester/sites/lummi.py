"""Lummi adapter — free AI-generated stock photos with real keyword search.

Lummi has a genuine search route (``/photos/{query}``) and serves content images
from ``assets.lummi.ai/assets/<hash>?auto=format&w=NNN`` with descriptive ``alt``
text (great for keyword matching). Two quirks handled here:
  * filter out the site's own UI images (only keep ``assets.lummi.ai`` content).
  * bump the thumbnail width (``?w=640``) up to ~1500 so we download a
    higher-res asset instead of the grid thumbnail.
"""

from __future__ import annotations

import re
from urllib.parse import quote

from ..crawl.media import ImageKind
from ..models import MediaCandidate
from .base import SiteAdapter
from .registry import SITES

_W_RE = re.compile(r"([?&]w=)\d+")


@SITES.register("lummi")
class LummiAdapter(SiteAdapter):
    name = "lummi"
    domains = ("www.lummi.ai", "lummi.ai")
    default_kind = "image"
    needs_scan = True
    note = "Free AI stock media. Search is /s/{type}/{query} where type=photo|illustration|3d. Choose with --type (default photo, or 'all' for every type)."

    # Lummi's searchable media types (all download as images).
    TYPES = ("photo", "illustration", "3d")

    def search_urls(
        self, query: str, *, url: str, pages: int = 1, options: dict | None = None
    ) -> list[str]:
        if not query:
            return [url]
        requested = (options or {}).get("type", "photo").lower()
        types = self.TYPES if requested == "all" else [
            t.strip() for t in requested.split(",") if t.strip() in self.TYPES
        ] or ["photo"]
        return [f"https://www.lummi.ai/s/{t}/{quote(query)}" for t in types]

    def extract(self, result, kind: str) -> list[MediaCandidate] | None:
        # Reuse the generic image extractor, then apply Lummi's two quirks.
        candidates = ImageKind().candidates(result)
        out = []
        for c in candidates:
            if "assets.lummi.ai" not in c.src:  # drop UI chrome
                continue
            c.src = self._upscale(c.src)
            out.append(c)
        return out

    def _upscale(self, src: str, width: int = 1500) -> str:
        if _W_RE.search(src):
            return _W_RE.sub(rf"\g<1>{width}", src)
        sep = "&" if "?" in src else "?"
        return f"{src}{sep}w={width}"
