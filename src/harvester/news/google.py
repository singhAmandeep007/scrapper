"""Google News source — the zero-key default.

Google News exposes a search RSS feed whose parameters line up exactly with the
pipeline's brief: ``q`` (topic, plus a ``when:Nd`` recency window), ``hl``
(language), ``gl`` (country), ``ceid`` (country:language). So "topic, region,
country, since N days" becomes one URL, no API key, sensible defaults.
"""

from __future__ import annotations

from urllib.parse import quote

from .base import NewsItem, NewsSource, fetch_feed, parse_feed
from .registry import NEWS_SOURCES


@NEWS_SOURCES.register("google")
class GoogleNewsSource:
    name = "google"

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
        # ``region`` is folded into the query as a free-text hint (Google News has
        # no separate region facet beyond country); e.g. topic="rate cut",
        # region="California" → "rate cut California".
        terms = query.strip()
        if region:
            terms = f"{terms} {region}".strip()
        window = f"{terms} when:{since_days}d" if since_days else terms
        url = (
            "https://news.google.com/rss/search?"
            f"q={quote(window)}&hl={language}-{country}&gl={country}&ceid={country}:{language}"
        )
        xml = await fetch_feed(url)
        return parse_feed(xml, query=query, limit=limit)
