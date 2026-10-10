"""The 'extract' task — structured extraction, LLM-optional.

Two modes, chosen by what the user supplies in ``spec.options``:
  * ``schema`` (path to a Crawl4AI CSS schema JSON) → deterministic, no LLM.
  * ``instruction`` (natural-language) → ``LLMExtractionStrategy`` (needs a provider).

The schema mode is the fast path you graduate to after ``site-learn`` has
generated a schema once — extraction then costs nothing.
"""

from __future__ import annotations

import json
from pathlib import Path

from crawl4ai import JsonCssExtractionStrategy, LLMExtractionStrategy

from .base import TASKS, TaskResult, save_page


@TASKS.register("extract")
class ExtractTask:
    name = "extract"

    async def run(self, ctx):  # type: ignore[override]
        spec = ctx.spec
        # The schema is inline (CLI and API both embed it, keeping task.json
        # self-contained); a path string is still accepted from older task.json files.
        schema = spec.options.get("schema")
        instruction = spec.options.get("instruction")

        if schema:
            if isinstance(schema, str):
                schema = json.loads(Path(schema).read_text(encoding="utf-8"))
            ctx.logger.step(f"extract via CSS schema {schema.get('name', '(unnamed)')} (no LLM)")
            strategy = JsonCssExtractionStrategy(schema)
        elif instruction:
            if spec.provider == "none":
                raise RuntimeError("--instruction needs an LLM provider; pass --provider")
            ctx.logger.step(f"extract via LLM instruction ({ctx.llm.name}/{ctx.llm.model})")
            strategy = LLMExtractionStrategy(
                llm_config=ctx.llm.crawl4ai_config(),
                extraction_type="schema",
                instruction=instruction,
                extra_args={"temperature": 0, "max_tokens": 1500},
            )
        else:
            raise RuntimeError("extract needs either a CSS schema (--schema <file>) or an instruction")

        result = await ctx.engine.fetch(spec.url, extraction=strategy)
        ctx.manifest.pages.append(save_page(ctx, result, index=0))

        content = result.extracted_content or ""
        path = ctx.write_text("extractions/000.json", content)
        ctx.manifest.extractions.append(ctx.rel(path))

        count = _count(content)
        ctx.manifest.stats["records"] = count
        return TaskResult(
            summary=f"Extracted {count} record(s) from {spec.url}",
            data={"extraction": content},
        )


def _count(content: str) -> int:
    try:
        parsed = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return 0
    return len(parsed) if isinstance(parsed, list) else 1
