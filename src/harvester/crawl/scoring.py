"""Matchers — score a media candidate's relevance to the user's query (0-1).

Three registered strategies, trading cost for semantic depth:
  * ``keyword``  token overlap on alt/desc/src, blended with Crawl4AI's own
                 heuristic score. No LLM, no network — the zero-API-key default.
  * ``vision``   ask a multimodal model whether the image matches the query.
                 Accurate for "black girl wearing hat"-style requests; costs a
                 call per image, so it only runs on candidates worth downloading.
  * ``hybrid``   keyword prefilter, then vision on the top-K survivors.

A matcher is one async callable + one registry entry, so new strategies (e.g. a
CLIP embedding matcher) drop in without touching the harvest pipeline.
"""

from __future__ import annotations

import re
from typing import Awaitable, Callable

from ..llm.base import LLMProvider
from ..models import MediaCandidate
from ..registry import Registry

# A matcher scores candidates in place and returns them (possibly reordered).
Matcher = Callable[..., Awaitable[list[MediaCandidate]]]
MATCHERS: Registry[object] = Registry("matcher")

_TOKEN = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> set[str]:
    return set(_TOKEN.findall(text.lower()))


def _overlap(query_tokens: set[str], text: str) -> float:
    if not query_tokens:
        return 0.0
    return len(query_tokens & _tokens(text)) / len(query_tokens)


def _keyword_score(candidate: MediaCandidate, query_tokens: set[str]) -> float:
    """Weighted blend that favours the *per-image* signal (alt/src) over the
    often page-shared ``desc`` and Crawl4AI's prominence heuristic.

    Without this split, every image on a page whose intro mentions the query
    terms scores identically; ``alt`` is what actually distinguishes one image
    from another.
    """
    prominence = min(candidate.source_score / 10.0, 1.0)
    if not query_tokens:
        return round(prominence, 4)
    alt_overlap = _overlap(query_tokens, f"{candidate.alt} {candidate.src}")
    desc_overlap = _overlap(query_tokens, candidate.desc)
    return round(0.6 * alt_overlap + 0.2 * desc_overlap + 0.2 * prominence, 4)


# Matchers are registered as thin classes exposing an async ``score`` method so
# they can carry config (query, provider, top_k) while staying registry-friendly.
@MATCHERS.register("keyword")
class KeywordMatcher:
    name = "keyword"

    def __init__(self, query: str, **_: object) -> None:
        self._tokens = _tokens(query or "")

    async def score(self, candidates: list[MediaCandidate], **_: object) -> list[MediaCandidate]:
        for candidate in candidates:
            candidate.match_score = _keyword_score(candidate, self._tokens)
        return sorted(candidates, key=lambda c: c.match_score, reverse=True)


@MATCHERS.register("order")
class OrderMatcher:
    """Keep discovery order — "the first N that pop up".

    When the URL is already a search result for the query (e.g. a Pexels search
    page), every item is relevant and the page's own ordering is what the user
    means by "first". Assigns a descending score by position so downstream
    ``--limit`` / sorting keep that order.
    """

    name = "order"

    def __init__(self, query: str = "", **_: object) -> None:
        pass

    async def score(self, candidates: list[MediaCandidate], **_: object) -> list[MediaCandidate]:
        n = len(candidates) or 1
        for position, candidate in enumerate(candidates):
            candidate.match_score = round(1.0 - position / n, 4)
        return candidates


@MATCHERS.register("vision")
class VisionMatcher:
    name = "vision"

    def __init__(self, query: str, provider: LLMProvider, top_k: int = 30, **_: object) -> None:
        self._query = query
        self._provider = provider
        self._top_k = top_k

    async def score(
        self, candidates: list[MediaCandidate], *, downloader=None, **_: object
    ) -> list[MediaCandidate]:
        import base64
        import json

        # Only pay for the most prominent candidates.
        ordered = sorted(candidates, key=lambda c: c.source_score, reverse=True)[: self._top_k]
        for candidate in ordered:
            try:
                data, _ct = await downloader(candidate.src)  # bytes for the model
                image_b64 = base64.b64encode(data).decode("ascii")
                reply = await self._provider.complete_vision(
                    f"Does this image match the description {self._query!r}? "
                    'Reply as JSON {"match": true|false, "score": 0.0-1.0}.',
                    image_b64,
                    schema={"type": "object", "properties": {
                        "match": {"type": "boolean"}, "score": {"type": "number"}}},
                )
                candidate.match_score = float(json.loads(reply).get("score", 0.0))
            except Exception:  # noqa: BLE001 - a failed judgement shouldn't kill the run
                candidate.match_score = 0.0
        return sorted(ordered, key=lambda c: c.match_score, reverse=True)


@MATCHERS.register("hybrid")
class HybridMatcher:
    name = "hybrid"

    def __init__(self, query: str, provider: LLMProvider, top_k: int = 30, **_: object) -> None:
        self._keyword = KeywordMatcher(query)
        self._vision = VisionMatcher(query, provider, top_k=top_k)

    async def score(
        self, candidates: list[MediaCandidate], *, downloader=None, **_: object
    ) -> list[MediaCandidate]:
        prefiltered = await self._keyword.score(candidates)
        top = prefiltered[: self._vision._top_k]
        return await self._vision.score(top, downloader=downloader)
