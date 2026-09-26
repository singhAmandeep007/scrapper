"""The 'site-learn' task — inspect a site once, cache a reusable SiteProfile.

Two things happen here, both idempotent:
  1. An adaptive digest of the site for the query (statistical → no LLM needed),
     which surfaces the most relevant pages and proves the site is reachable.
  2. If a provider is configured, an LLM generates a CSS extraction schema from a
     sample page. That schema is the durable payload — every later ``extract`` or
     ``media-harvest`` on this domain reuses it for free.

The profile is written to ``profiles/<domain>.json`` (shared across runs) and a
copy is kept in the task folder for provenance.
"""

from __future__ import annotations

from ..crawl.profiles import generate_media_schema, load_profile, save_profile
from ..models import SiteProfile
from .base import TASKS, TaskResult, markdown_text, save_page


@TASKS.register("site-learn")
class SiteLearnTask:
    name = "site-learn"

    async def run(self, ctx):  # type: ignore[override]
        spec = ctx.spec
        domain = spec.domain()
        query = spec.query or "the primary content and media on this site"

        existing = load_profile(ctx.settings.profiles_dir, domain)
        if existing and existing.source == "handwritten":
            ctx.logger.info(f"hand-written profile for {domain} exists; keeping it")
            ctx.write_json("state/profile.json", existing)
            return TaskResult(summary=f"Using hand-written profile for {domain}", data={})

        # 1) Fetch a representative page (also the schema-generation sample).
        ctx.logger.step(f"fetch sample page for {domain}")
        sample = await ctx.engine.fetch(spec.url)
        ctx.manifest.pages.append(save_page(ctx, sample, index=0))

        # 2) Adaptive digest — cheap reachability + relevance probe.
        try:
            ctx.logger.step(f"adaptive digest for query {query!r} (statistical)")
            state = await ctx.engine.adaptive(
                spec.url, query, state_path=ctx.path("state", "adaptive.jsonl"),
                max_pages=min(spec.max_pages, 10),
            )
            ctx.manifest.stats["adaptive_confidence"] = getattr(state, "confidence", None)
        except Exception as error:  # noqa: BLE001 - digest is a best-effort probe
            ctx.logger.warn(f"adaptive digest skipped: {error}")

        # 3) One-time schema generation (only if an LLM is available).
        media_schema = None
        if ctx.llm.available:
            ctx.logger.step(f"generating CSS schema with {ctx.llm.name}/{ctx.llm.model}")
            media_schema = await generate_media_schema(sample.html, ctx.llm, query=query)
            if media_schema:
                ctx.logger.info("schema generated and validated")
            else:
                ctx.logger.warn("schema generation returned nothing; profile has no schema")
        else:
            ctx.logger.info("no LLM provider; profile will have no extraction schema")

        profile = SiteProfile(
            domain=domain,
            media_schema=media_schema,
            notes=f"generated from {spec.url}; markdown={len(markdown_text(sample.markdown))} chars",
            source="generated",
        )
        path = save_profile(ctx.settings.profiles_dir, profile)
        ctx.write_json("state/profile.json", profile)
        ctx.logger.info(f"profile saved to {path}")

        return TaskResult(
            summary=f"Learned {domain} → {path} (schema={'yes' if media_schema else 'no'})",
            data={"profile_path": str(path)},
        )
