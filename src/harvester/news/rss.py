"""Generic RSS/Atom source — point it at any feed URL.

For a specific outlet or an aggregator feed you already trust. The feed URL comes
from ``options.feed``; results are optionally keyword-filtered by the query since
a plain feed has no server-side search.
"""

from __future__ import annotations

import re

from .base import NewsItem, fetch_feed, parse_feed
from .registry import NEWS_SOURCES


@NEWS_SOURCES.register("rss")
class RssSource:
    name = "rss"

    def __init__(self, feed: str | None = None) -> None:
        self.feed = feed

    async def fetch(
        self,
        query: str,
        *,
        country: str = "US",
        language: str = "en",
        region: str | None = None,
        since_days: int = 7,
        limit: int = 20,
    ) -> list[NewsItem]:
        if not self.feed:
            raise RuntimeError("rss source needs a feed URL (options.feed=...)")
        items = parse_feed(await fetch_feed(self.feed), query=query, limit=limit * 3)
        if query:
            terms = [t for t in re.findall(r"[a-z0-9]+", query.lower()) if len(t) > 2]
            if terms:
                pattern = re.compile(r"\b(" + "|".join(terms) + r")", re.I)
                items = [i for i in items if pattern.search(f"{i.title} {i.summary}")]
        return items[:limit]
