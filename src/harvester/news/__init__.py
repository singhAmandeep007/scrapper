"""News acquisition — harvester's second acquisition layer, beside media.

"Extend the harvester to fetch anything we need": the same registry discipline
as media adapters, applied to news. A ``NewsSource`` is one class + one registry
entry; ``resolve`` picks one by name. Google News (RSS) is the zero-key default
and maps topic/region/country/language straight onto its feed parameters.
"""

from __future__ import annotations

from .base import NewsItem, NewsSource
from .registry import NEWS_SOURCES, resolve

# Import for the registration side effects.
from . import google as _google  # noqa: F401
from . import rss as _rss  # noqa: F401

__all__ = ["NewsItem", "NewsSource", "NEWS_SOURCES", "resolve"]
