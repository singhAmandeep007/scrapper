"""NEWS_SOURCES registry + resolver — mirrors the media adapter/provider pattern."""

from __future__ import annotations

from ..registry import Registry
from .base import NewsSource

NEWS_SOURCES: Registry[NewsSource] = Registry("news source")


def resolve(name: str | None) -> NewsSource:
    return NEWS_SOURCES.create(name or "google")
