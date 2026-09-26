"""CrawlEngine — the single seam through which every task touches Crawl4AI.

Tasks never construct ``AsyncWebCrawler`` themselves; they ask the engine for a
``fetch`` (one page), a ``deep_crawl`` (relevance-scored traversal), or an
``adaptive`` digest (gather-until-sufficient). Centralising this keeps browser
config, caching, and download-path wiring in one place and makes the tasks read
as pipelines rather than crawler plumbing.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

from crawl4ai import (
    AdaptiveConfig,
    AdaptiveCrawler,
    AsyncWebCrawler,
    BestFirstCrawlingStrategy,
    BrowserConfig,
    CacheMode,
    ContentTypeFilter,
    CrawlerRunConfig,
    CrawlResult,
    DomainFilter,
    ExtractionStrategy,
    FilterChain,
    KeywordRelevanceScorer,
)

from .. import net


class CrawlError(RuntimeError):
    """A crawl that returned unsuccessfully — retryable as a transient failure."""


@dataclass
class PageScan:
    """Page-interaction settings for lazy-loaded / infinite-scroll SPAs (Pexels,
    image/video galleries). Off by default; a task opts in via spec.options.
    """

    scan_full_page: bool = False
    scroll_delay: float = 0.5
    max_scroll_steps: int = 0  # 0 = crawl4ai default
    wait_for: str | None = None
    page_timeout: int = 60000

    def apply(self, config: "CrawlerRunConfig") -> None:
        if not self.scan_full_page:
            return
        config.scan_full_page = True
        config.scroll_delay = self.scroll_delay
        if self.max_scroll_steps:
            config.max_scroll_steps = self.max_scroll_steps
        if self.wait_for:
            config.wait_for = self.wait_for
        config.page_timeout = self.page_timeout


class CrawlEngine:
    def __init__(
        self, downloads_path: Path | None = None, *, retries: int = 3, backoff: float = 1.5
    ) -> None:
        self._downloads_path = downloads_path
        self._retries = retries
        self._backoff = backoff
        self._browser = self._build_browser()

    def _build_browser(self, auth: Any = None) -> BrowserConfig:
        # accept_downloads only matters for click-to-download flows; for images
        # we usually fetch bytes ourselves, but wiring the path here means the
        # browser and our downloader agree on one location. ``auth`` (a SiteAuth)
        # injects cookies / storage_state / headers for gated sites.
        kwargs: dict[str, Any] = dict(
            headless=True,
            accept_downloads=self._downloads_path is not None,
            downloads_path=str(self._downloads_path) if self._downloads_path else None,
        )
        if auth is not None:
            if getattr(auth, "cookies", None):
                kwargs["cookies"] = auth.cookies
            if getattr(auth, "headers", None):
                kwargs["headers"] = auth.headers
            if getattr(auth, "storage_state", None):
                kwargs["storage_state"] = auth.storage_state
        return BrowserConfig(**kwargs)

    def set_auth(self, auth: Any) -> None:
        """Rebuild the browser with a site's credentials (no-op if empty)."""
        if auth is not None and getattr(auth, "any", lambda: False)():
            self._browser = self._build_browser(auth)

    async def fetch(
        self,
        url: str,
        *,
        screenshot: bool = False,
        extraction: ExtractionStrategy | None = None,
        exclude_external_images: bool = False,
        scan: PageScan | None = None,
    ) -> CrawlResult:
        config = CrawlerRunConfig(
            cache_mode=CacheMode.BYPASS,
            screenshot=screenshot,
            extraction_strategy=extraction,
            exclude_external_images=exclude_external_images,
        )
        if scan:
            scan.apply(config)

        async def once() -> CrawlResult:
            async with AsyncWebCrawler(config=self._browser) as crawler:
                result = await crawler.arun(url=url, config=config)
            if not result.success:
                raise CrawlError(result.error_message or f"Crawl failed for {url}")
            return result

        # Retry transient crawl failures (timeouts, resets, flaky renders).
        return await net.retry_async(
            once, retries=self._retries, backoff=self._backoff,
            exceptions=(CrawlError, OSError),
        )

    async def deep_crawl(
        self,
        url: str,
        *,
        keywords: list[str] | None = None,
        max_pages: int = 20,
        max_depth: int = 2,
        include_external: bool = False,
        allowed_domains: list[str] | None = None,
        scan: PageScan | None = None,
    ) -> AsyncIterator[CrawlResult]:
        """Relevance-first traversal, yielding results as they arrive (streaming).

        Uses ``BestFirstCrawlingStrategy`` so the highest-scoring URLs (by
        keyword match) are visited first — we spend the page budget where the
        query is most likely to be satisfied.
        """
        filters: list[Any] = [ContentTypeFilter(allowed_types=["text/html"])]
        if allowed_domains:
            filters.append(DomainFilter(allowed_domains=allowed_domains))

        scorer = (
            KeywordRelevanceScorer(keywords=keywords, weight=0.7) if keywords else None
        )
        strategy = BestFirstCrawlingStrategy(
            max_depth=max_depth,
            max_pages=max_pages,
            include_external=include_external,
            url_scorer=scorer,
            filter_chain=FilterChain(filters),
        )
        config = CrawlerRunConfig(
            cache_mode=CacheMode.BYPASS,
            deep_crawl_strategy=strategy,
            stream=True,
        )
        if scan:
            scan.apply(config)
        async with AsyncWebCrawler(config=self._browser) as crawler:
            async for result in await crawler.arun(url=url, config=config):
                yield result

    async def adaptive(
        self,
        url: str,
        query: str,
        *,
        state_path: Path | None = None,
        max_pages: int = 20,
        strategy: str = "statistical",
    ) -> Any:
        """Gather pages until confident enough — the "learn a site" primitive.

        The default ``statistical`` strategy needs no LLM, so site-learning has
        a zero-API-key path. State is persisted so a run can resume.
        """
        config = AdaptiveConfig(
            strategy=strategy,
            max_pages=max_pages,
            save_state=state_path is not None,
            state_path=str(state_path) if state_path else None,
        )
        async with AsyncWebCrawler(config=self._browser) as crawler:
            adaptive = AdaptiveCrawler(crawler, config=config)
            return await adaptive.digest(start_url=url, query=query)
