"""Pydantic data models — the contracts written to disk in each task folder.

These are deliberately plain and JSON-round-trippable: ``task.json`` is
hand-editable and re-runnable, ``manifest.json`` is the index a human (or a
downstream n8n node) reads to find everything a run produced. API keys never
live here — they come from the environment (sibling invariant).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TaskSpec(BaseModel):
    """The unit of work — everything needed to reproduce a run.

    Resolution order is ``Settings defaults < SiteProfile < task.json`` (see
    ``config.resolve_spec``); this model holds the fully-resolved result.
    """

    task: str = Field(description="registry key: crawl | extract | site-learn | media-harvest")
    url: str

    # What the user is after. For media-harvest this is the search context, e.g.
    # "blue dolphins" or "black girl wearing hat".
    query: str | None = None

    # LLM selection (provider "none" means no LLM — the zero-API-key path).
    provider: str = "none"
    model: str | None = None

    # Discovery / crawl budget.
    max_pages: int = 20
    max_depth: int = 2

    # media-harvest knobs. media_kind=None lets the site adapter pick its default.
    media_kind: str | None = None
    match: str = "keyword"  # keyword | order | vision | hybrid
    limit: int = 20
    min_score: float = 0.0

    # Escape hatch for task-specific extras without schema churn.
    options: dict[str, Any] = Field(default_factory=dict)

    def domain(self) -> str:
        from urllib.parse import urlparse

        return urlparse(self.url).netloc


class MediaCandidate(BaseModel):
    """One discovered media item, before download and ranking."""

    src: str
    kind: str = "image"
    alt: str = ""
    desc: str = ""
    # Crawl4AI's own heuristic relevance score (0-10 for images).
    source_score: float = 0.0
    width: int | None = None
    height: int | None = None
    page_url: str | None = None
    # Our matcher's score (0-1) against the query, filled in during ranking.
    match_score: float = 0.0
    extra: dict[str, Any] = Field(default_factory=dict)


class MediaItem(BaseModel):
    """A downloaded item — a MediaCandidate plus where it landed on disk."""

    candidate: MediaCandidate
    path: str
    bytes: int
    content_type: str | None = None
    matcher: str = "keyword"
    downloaded_at: str = Field(default_factory=_now)


class PageRecord(BaseModel):
    """Provenance for one crawled page saved under ``pages/``."""

    index: int
    url: str
    success: bool
    score: float = 0.0
    depth: int = 0
    markdown_path: str | None = None
    html_path: str | None = None
    screenshot_path: str | None = None
    result_path: str | None = None
    error: str | None = None


JobStatus = Literal["queued", "running", "ok", "error", "cancelled"]
# Statuses after which a job will never change again.
TERMINAL_STATUSES: frozenset[str] = frozenset({"ok", "error", "cancelled"})


class JobOutcome(BaseModel):
    """What a finished task reported: its one-line summary plus task-specific data
    (e.g. ``downloaded``/``candidates`` for media-harvest, ``preview`` for crawl)."""

    summary: str
    data: dict[str, Any] = Field(default_factory=dict)


class Manifest(BaseModel):
    """The index of a task folder — the one file to read to understand a run."""

    task_id: str
    spec: TaskSpec
    # Who started the run: the CLI, or the long-running service (REST / MCP).
    # The service only recovers its own interrupted jobs on restart.
    origin: Literal["cli", "service"] = "cli"
    started_at: str = Field(default_factory=_now)
    finished_at: str | None = None
    status: JobStatus = "running"
    error: str | None = None
    result: JobOutcome | None = None
    pages: list[PageRecord] = Field(default_factory=list)
    media: list[MediaItem] = Field(default_factory=list)
    extractions: list[str] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)


class SiteProfile(BaseModel):
    """What the LLM (or a human) has learned about a website — "one module per site".

    Generated once via adaptive crawling + ``generate_schema`` and cached to
    ``profiles/<domain>.json``; thereafter extraction is deterministic and free.
    A hand-written module is the same JSON with ``source="handwritten"``.
    """

    domain: str
    # e.g. "https://site.com/search?q={query}&page={page}". {query}/{page} substituted.
    search_url_template: str | None = None
    # Optional: the media kind this profile targets (so --kind isn't required).
    default_kind: str | None = None
    # Reusable Crawl4AI CSS schema for structured extraction on this site.
    media_schema: dict[str, Any] | None = None
    pagination: dict[str, Any] | None = None
    notes: str | None = None
    source: Literal["handwritten", "generated"] = "generated"
    created_at: str = Field(default_factory=_now)


# Kept from the original main.py as a ready-made extraction schema / example.
class ArticleSummary(BaseModel):
    title: str = Field(description="The article title")
    summary: str = Field(description="A concise summary in two or three sentences")
    key_points: list[str] = Field(description="The most important points from the article")
