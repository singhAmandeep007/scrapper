"""The 'news' task — fetch headlines for a brief into the job folder.

This is the pipeline's first stage in harvester terms: topic/region/country/
recency → ``news.json`` (a list of NewsItems). A downstream step (or the review
UI) then lets a human pick which stories become the video. Zero-key by default
via Google News.
"""

from __future__ import annotations

from ..news import NEWS_SOURCES
from .base import TASKS, TaskResult


@TASKS.register("news")
class NewsTask:
    name = "news"

    async def run(self, ctx):  # type: ignore[override]
        spec = ctx.spec
        opts = spec.options
        source_name = opts.get("source", "google")
        query = spec.query or ""
        country = opts.get("country", "US")
        language = opts.get("language", "en")
        region = opts.get("region")
        since_days = int(opts.get("since_days", 7))

        ctx.logger.step(
            f"news source={source_name} query={query!r} country={country} "
            f"region={region} lang={language} since={since_days}d limit={spec.limit}"
        )

        # rss needs a feed URL; google and others take no constructor args.
        if source_name == "rss":
            source = NEWS_SOURCES.create("rss", feed=opts.get("feed"))
        else:
            source = NEWS_SOURCES.create(source_name)

        items = await source.fetch(
            query, country=country, language=language, region=region,
            since_days=since_days, limit=spec.limit,
        )
        for item in items:
            ctx.logger.info(f"• {item.source or '?':22} {item.title[:70]}")

        path = ctx.write_json("news.json", [i.model_dump() for i in items])
        ctx.manifest.stats.update(
            {"source": source_name, "query": query, "country": country,
             "region": region, "news_count": len(items)}
        )
        ctx.manifest.extractions.append(ctx.rel(path))

        return TaskResult(
            summary=f"Fetched {len(items)} stories for {query!r} → {ctx.rel(path)}",
            data={"count": len(items), "news_path": str(path)},
        )
