"""The 'crawl' task — fetch one page to Markdown, optionally summarise it.

This preserves the original tool's default behaviour: a plain crawl prints
Markdown; with a provider it also produces a structured ``ArticleSummary``.
``--vision`` (spec.options["vision"]) screenshots the page and asks a multimodal
model instead of reading the text.
"""

from __future__ import annotations

from ..llm.ollama import OllamaProvider
from ..models import ArticleSummary
from .base import TASKS, TaskResult, markdown_text, save_page

_SUMMARY_PROMPT = (
    "Extract the article title, a concise summary, and the key points from this "
    "crawled Markdown. Return only information present in the page:\n\n"
)


@TASKS.register("crawl")
class CrawlTask:
    name = "crawl"

    async def run(self, ctx):  # type: ignore[override]
        spec = ctx.spec
        vision = bool(spec.options.get("vision"))
        ctx.logger.step(f"crawl {spec.url} (provider={spec.provider}, vision={vision})")

        result = await ctx.engine.fetch(spec.url, screenshot=vision)
        record = save_page(ctx, result, index=0)
        ctx.manifest.pages.append(record)
        markdown = markdown_text(result.markdown)

        extraction: str | None = None
        if vision:
            extraction = await self._vision_summary(ctx, result)
        elif spec.provider != "none":
            extraction = await self._text_summary(ctx, markdown)

        if extraction:
            path = ctx.write_text("extractions/000.json", extraction)
            ctx.manifest.extractions.append(ctx.rel(path))

        # Optional convenience mirror of the Markdown to a user-named file.
        output = spec.options.get("output")
        if output:
            from pathlib import Path

            out_path = Path(output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(markdown, encoding="utf-8")
            ctx.logger.info(f"markdown mirrored to {out_path}")

        ctx.manifest.stats["markdown_chars"] = len(markdown)
        preview = markdown[:2000]
        return TaskResult(
            summary=f"Crawled {spec.url} → {len(markdown)} chars of Markdown",
            data={"preview": preview, "extraction": extraction},
        )

    async def _text_summary(self, ctx, markdown: str) -> str:
        ctx.logger.info(f"summarising with {ctx.llm.name}/{ctx.llm.model}")
        schema = ArticleSummary.model_json_schema()
        return await ctx.llm.complete(_SUMMARY_PROMPT + markdown, schema=schema)

    async def _vision_summary(self, ctx, result) -> str:
        if not result.screenshot:
            raise RuntimeError("vision mode requested but no screenshot was captured")
        provider = ctx.vision
        if isinstance(provider, OllamaProvider):
            await provider.validate_vision()
        ctx.logger.info(f"vision analysis with {provider.name}/{provider.model}")
        schema = ArticleSummary.model_json_schema()
        return await provider.complete_vision(
            "Analyze the webpage screenshot and extract its title, summary, and key points.",
            result.screenshot,
            schema=schema,
        )
