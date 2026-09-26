"""Task contract + the TASKS registry.

A task is one class with one async method: ``run(ctx) -> TaskResult``. The CLI
turns every registered task into a subcommand automatically, so adding a
capability is one file + one ``@TASKS.register`` line — no CLI, no dispatch edit.
Shared helpers for saving a crawled page live here so every task records
provenance the same way.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from crawl4ai import CrawlResult

from ..context import RunContext
from ..models import PageRecord
from ..registry import Registry


@dataclass
class TaskResult:
    """What a task hands back to the CLI for a human-facing summary."""

    summary: str
    data: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class Task(Protocol):
    name: str

    async def run(self, ctx: RunContext) -> TaskResult: ...


TASKS: Registry[Task] = Registry("task")


def markdown_text(markdown: Any) -> str:
    """Crawl4AI markdown may be a str or an object with ``raw_markdown``."""
    if isinstance(markdown, str):
        return markdown
    return getattr(markdown, "raw_markdown", str(markdown))


def save_page(ctx: RunContext, result: CrawlResult, index: int) -> PageRecord:
    """Persist one crawled page under ``pages/`` and return its manifest record."""
    stem = f"pages/{index:03d}"
    record = PageRecord(
        index=index,
        url=result.url,
        success=result.success,
        score=float((result.metadata or {}).get("score", 0.0)),
        depth=int((result.metadata or {}).get("depth", 0)),
        error=result.error_message,
    )
    if result.success:
        md = markdown_text(result.markdown)
        record.markdown_path = ctx.rel(ctx.write_text(f"{stem}.md", md))
        if result.screenshot:
            import base64

            png = ctx.path(f"{stem}.png")
            png.write_bytes(base64.b64decode(result.screenshot))
            record.screenshot_path = ctx.rel(png)
    return record
