"""The 'media-harvest' task — the flagship: find media matching a query, download it.

Every per-site decision is delegated to a **SiteAdapter** (resolved by domain, or
forced with ``--site``): where to search, whether to scroll, how to extract media,
which candidates to keep, and how to authenticate. The pipeline itself stays
generic:

  1. Resolve the site adapter; let it pick the media kind, search URLs, scan need.
  2. Crawl those URLs (relevance-scored deep crawl), saving each page.
  3. Get candidates from ``adapter.extract`` (site-specific) or the generic
     ``MEDIA_KINDS`` (``result.media``); keep those ``adapter.accept`` approves.
  4. Rank the pool with the chosen matcher (keyword / order / vision / hybrid).
  5. Download the top ``limit`` above ``min_score`` into ``media/`` with sidecar
     metadata, recording everything in the manifest.

Works with no API keys (deep-crawl + keyword/order); an LLM/vision provider
upgrades discovery and match accuracy.
"""

from __future__ import annotations

import asyncio

from .. import net
from ..crawl.engine import PageScan
from ..crawl.media import MEDIA_KINDS
from ..crawl.scoring import MATCHERS
from ..models import MediaItem, PageRecord
from ..sites import resolve as resolve_site
from .base import TASKS, TaskResult, save_page


@TASKS.register("media-harvest")
class MediaHarvestTask:
    name = "media-harvest"

    async def run(self, ctx):  # type: ignore[override]
        spec = ctx.spec
        query = spec.query or ""
        adapter = resolve_site(
            spec.domain(),
            profiles_dir=ctx.settings.profiles_dir,
            force=spec.options.get("site"),
        )
        kind_name = spec.media_kind or adapter.default_kind or "image"
        kind = MEDIA_KINDS.create(kind_name)
        ctx.logger.step(
            f"media-harvest {spec.domain()} site={adapter.name} kind={kind_name} "
            f"match={spec.match} query={query!r} limit={spec.limit}"
        )

        # Auth for gated sites (Pixverse): rebuild the browser with the session.
        auth = adapter.auth(ctx.settings)
        if auth.any():
            ctx.logger.info("applying site auth (cookies/storage_state)")
            ctx.engine.set_auth(auth)

        # --- custom API harvest (bypasses HTML crawl) if the adapter defines it -
        pool = await adapter.harvest(ctx, spec)
        if pool is not None:
            ctx.logger.info(f"adapter API harvest → {len(pool)} candidate(s)")
            return await self._rank_and_download(ctx, spec, kind, kind_name, pool)

        start_urls = adapter.search_urls(
            query, url=spec.url, pages=int(spec.options.get("pages", 1)), options=spec.options
        )
        if start_urls != [spec.url]:
            ctx.logger.info(f"site search URLs → {start_urls}")
        scan = self._page_scan(spec, adapter)

        # --- crawl pages and pool candidates (adapter extraction + filter) ----
        pool = []
        index = 0
        for start in start_urls:
            async for result in ctx.engine.deep_crawl(
                start,
                keywords=query.split() or None,
                max_pages=spec.max_pages,
                max_depth=spec.max_depth,
                allowed_domains=[spec.domain()],
                scan=scan,
            ):
                record: PageRecord = save_page(ctx, result, index=index)
                ctx.manifest.pages.append(record)
                index += 1
                if not result.success:
                    continue
                found = adapter.extract(result, kind_name)
                if found is None:  # adapter defers to the generic media buckets
                    found = kind.candidates(result)
                kept = [c for c in found if adapter.accept(c, spec)]
                pool.extend(kept)
                ctx.logger.info(
                    f"page {result.url} → {len(found)} {kind_name}(s), {len(kept)} kept"
                )

        ctx.logger.info(f"pooled {len(pool)} candidate(s) from {index} page(s)")
        if not pool:
            hint = f" ({adapter.note})" if adapter.note else ""
            return TaskResult(summary=f"No {kind_name} candidates found{hint}", data={"count": 0})

        return await self._rank_and_download(ctx, spec, kind, kind_name, pool)

    # ------------------------------------------------------------------------
    async def _rank_and_download(self, ctx, spec, kind, kind_name, pool):
        """Shared tail for both the crawl and API-harvest paths: rank the pool
        with the chosen matcher, then download the top ``limit`` to ``media/``."""
        if not pool:
            return TaskResult(summary=f"No {kind_name} candidates found", data={"count": 0})

        settings = ctx.settings
        limiter = net.RateLimiter(settings.rate_limit_delay)
        matcher = self._build_matcher(spec, ctx)
        ranked = await matcher.score(
            pool,
            downloader=lambda url: net.fetch_bytes(
                url, timeout=settings.http_timeout, retries=settings.retries, limiter=limiter
            ),
        )

        keep = [c for c in ranked if c.match_score >= spec.min_score][: spec.limit]
        ctx.logger.step(
            f"downloading {len(keep)} of {len(ranked)} candidate(s) "
            f"({settings.download_concurrency}-way, retries={settings.retries})"
        )
        media_dir = ctx.path("media")
        semaphore = asyncio.Semaphore(settings.download_concurrency)

        async def fetch_one(rank: int, candidate) -> "MediaItem | None":
            async with semaphore:
                try:
                    path, size, content_type = await kind.download(
                        candidate, media_dir, stem=f"{rank:03d}",
                        limiter=limiter, retries=settings.retries,
                        timeout=settings.download_timeout,
                    )
                except Exception as error:  # noqa: BLE001 - skip a bad URL, keep the batch
                    ctx.logger.warn(f"download failed for {candidate.src}: {error}")
                    return None
                item = MediaItem(
                    candidate=candidate, path=ctx.rel(path), bytes=size,
                    content_type=content_type, matcher=spec.match,
                )
                ctx.write_json(f"media/{rank:03d}.meta.json", item)
                ctx.logger.info(
                    f"saved {path.name} score={candidate.match_score:.3f} src={candidate.src}"
                )
                return item

        results = await asyncio.gather(*(fetch_one(i, c) for i, c in enumerate(keep)))
        # Append in rank order (gather preserves input order) for a stable manifest.
        downloaded_items = [item for item in results if item is not None]
        ctx.manifest.media.extend(downloaded_items)
        downloaded = len(downloaded_items)

        ctx.manifest.stats.update(
            {"kind": kind_name, "candidates": len(pool),
             "ranked": len(ranked), "downloaded": downloaded}
        )
        return TaskResult(
            summary=f"Harvested {downloaded} {kind_name}(s) for {spec.query!r} (job {ctx.task_id})",
            data={"downloaded": downloaded, "candidates": len(pool)},
        )

    # ------------------------------------------------------------------------
    def _page_scan(self, spec, adapter) -> PageScan | None:
        """Full-page scroll if the user asked (--scan) or the site needs it."""
        if not (spec.options.get("scan") or adapter.needs_scan):
            return None
        return PageScan(
            scan_full_page=True,
            scroll_delay=float(spec.options.get("scroll_delay", 0.6)),
            max_scroll_steps=int(spec.options.get("max_scroll_steps", 12)),
            wait_for=spec.options.get("wait_for") or adapter.wait_for,
        )

    def _build_matcher(self, spec, ctx):
        if spec.match in ("keyword", "order"):
            return MATCHERS.create(spec.match, query=spec.query or "")
        # vision / hybrid need a multimodal provider.
        provider = ctx.vision
        if not provider.available:
            ctx.logger.warn(
                f"match={spec.match} needs an LLM provider; falling back to keyword"
            )
            return MATCHERS.create("keyword", query=spec.query or "")
        top_k = int(spec.options.get("vision_top_k", 30))
        return MATCHERS.create(spec.match, query=spec.query or "", provider=provider, top_k=top_k)
