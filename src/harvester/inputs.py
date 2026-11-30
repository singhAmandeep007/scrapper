"""Typed task inputs: the one definition of what each task accepts.

The CLI flags, the REST request bodies, and the MCP tool parameters are all
generated from these models, so the three interfaces cannot drift apart. Each
model turns into the partial spec dict that ``config.resolve_spec`` layers over
the env defaults: fields that ``TaskSpec`` knows go top-level, the rest land in
``TaskSpec.options``.

    from harvester.inputs import INPUTS

    model = INPUTS["media-harvest"]
    partial = model(url="https://ncs.io/music", query="electronic").to_partial()
    # {"task": "media-harvest", "url": "...", "query": "electronic", "limit": 20, ...}

Adding a task input is one class plus one ``@INPUTS.register`` line.
"""

from __future__ import annotations

from typing import Annotated, Any, ClassVar

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, WithJsonSchema

from .crawl.media import MEDIA_KINDS
from .crawl.scoring import MATCHERS
from .models import TaskSpec
from .news import NEWS_SOURCES
from .registry import Registry
from .sites import SITES

# =============================================================================
# Registry-backed choices
# =============================================================================


def _choice(registry: Registry[Any], extra: tuple[str, ...] = ()) -> Any:
    """A string constrained to a registry's names, advertised as a JSON-schema
    ``enum`` so agents and API clients see the valid values up front."""
    names = [*registry.names(), *extra]

    def check(value: str) -> str:
        if value not in names:
            raise ValueError(f"must be one of: {', '.join(names)}")
        return value

    return Annotated[str, AfterValidator(check), WithJsonSchema({"type": "string", "enum": names})]


MatchName = _choice(MATCHERS)
MediaKindName = _choice(MEDIA_KINDS)
SiteName = _choice(SITES)
NewsSourceName = _choice(NEWS_SOURCES)

# =============================================================================
# Base models
# =============================================================================


class TaskInput(BaseModel):
    """Base for every task input. Subclasses set ``task`` and declare fields.

    ``renames`` maps an input field to its spec/option key when the public name
    differs (``kind`` -> ``media_kind``)."""

    model_config = ConfigDict(extra="forbid")

    task: ClassVar[str]
    renames: ClassVar[dict[str, str]] = {}

    def to_partial(self) -> dict[str, Any]:
        """The partial spec dict for ``resolve_spec`` (unset/None fields dropped)."""
        partial: dict[str, Any] = {"task": self.task, "url": ""}
        options: dict[str, Any] = {}
        for name, value in self.model_dump(exclude_none=True).items():
            if value is False:
                continue  # unset boolean flags stay out of task.json, as before
            key = self.renames.get(name, name)
            if key in TaskSpec.model_fields:
                partial[key] = value
            else:
                options[key] = value
        if options:
            partial["options"] = options
        return partial

    @classmethod
    def from_spec(cls, spec: TaskSpec, overrides: dict[str, Any] | None = None) -> "TaskInput":
        """Rebuild an input from a saved spec (the inverse of ``to_partial``), then
        apply ``overrides``. Spec keys the model doesn't declare (CLI-only options
        like ``output``) are dropped, so a re-run can never pick them up.

            MediaHarvestInput.from_spec(manifest.spec, {"limit": 10, "scan": True})
        """
        values: dict[str, Any] = {}
        for name in cls.model_fields:
            key = cls.renames.get(name, name)
            value = getattr(spec, key) if key in TaskSpec.model_fields else spec.options.get(key)
            if value is not None and value != "":
                values[name] = value
        return cls(**(values | (overrides or {})))


class LLMInput(TaskInput):
    """Fields shared by tasks that can use an LLM."""

    provider: str | None = Field(
        None, description="none | ollama | gemini | <litellm provider/model>. Default: env LLM_PROVIDER."
    )
    model: str | None = Field(None, description="Model name (without provider prefix for ollama/gemini)")


INPUTS: Registry[TaskInput] = Registry("task input")

# =============================================================================
# Task inputs
# =============================================================================


@INPUTS.register("crawl")
class CrawlInput(LLMInput):
    """Crawl one page to Markdown, with an optional LLM summary or vision analysis."""

    task: ClassVar[str] = "crawl"

    url: str = Field(description="Page URL")
    vision: bool = Field(False, description="Screenshot the page and analyse it with a multimodal model")


@INPUTS.register("extract")
class ExtractInput(LLMInput):
    """Structured extraction from one page: a Crawl4AI CSS schema (no LLM) or an LLM instruction."""

    task: ClassVar[str] = "extract"
    renames: ClassVar[dict[str, str]] = {"css_schema": "schema"}

    url: str = Field(description="Page URL")
    css_schema: dict[str, Any] | None = Field(
        None, description="Crawl4AI JsonCssExtractionStrategy schema (no LLM needed)"
    )
    instruction: str | None = Field(None, description="Natural-language extraction instruction (needs an LLM provider)")


@INPUTS.register("site-learn")
class SiteLearnInput(LLMInput):
    """Inspect a site once and cache a SiteProfile under profiles/<domain>.json."""

    task: ClassVar[str] = "site-learn"

    url: str = Field(description="A representative page on the site")
    query: str | None = Field(None, description="What you will be looking for on this site")
    max_pages: int = Field(10, ge=1, le=200, description="Pages to sample while learning")


@INPUTS.register("media-harvest")
class MediaHarvestInput(LLMInput):
    """Find media (images, video, audio) matching a query on a site and download it."""

    task: ClassVar[str] = "media-harvest"
    renames: ClassVar[dict[str, str]] = {"kind": "media_kind"}

    url: str = Field(description="Start URL (a site home or search page)")
    query: str = Field(description="What to look for, e.g. 'blue dolphins'")
    kind: MediaKindName | None = Field(None, description="Media kind. Default: the site adapter's")
    site: SiteName | None = Field(None, description="Force a site adapter. Default: auto by domain")
    type: str | None = Field(None, description="Site-specific media facet, e.g. Lummi: photo|illustration|3d|all")
    match: MatchName | None = Field(None, description="Ranking strategy. Default: env HARVEST_MATCH")
    limit: int = Field(20, ge=1, le=500, description="Max items to download")
    max_pages: int = Field(20, ge=1, le=500, description="Crawl budget in pages")
    max_depth: int = Field(2, ge=0, le=10, description="Link depth from the start URL")
    min_score: float = Field(0.0, ge=0.0, le=1.0, description="Drop candidates scoring below this")
    scan: bool = Field(False, description="Full-page scroll to load lazy media (SPAs like Pexels)")
    wait_for: str | None = Field(None, description="Crawl4AI wait_for before scraping, e.g. 'css:video'")


@INPUTS.register("news")
class NewsInput(TaskInput):
    """Fetch recent news headlines for a topic (zero-key Google News by default)."""

    task: ClassVar[str] = "news"

    query: str = Field(description="Topic, e.g. 'Nvidia earnings'")
    source: NewsSourceName = Field("google", description="News source")
    feed: str | None = Field(None, description="Feed URL (source=rss)")
    country: str = Field("US", description="ISO country code")
    region: str | None = Field(None, description="Free-text region hint, e.g. 'California'")
    language: str = Field("en", description="Language code")
    since_days: int = Field(7, ge=1, le=365, description="Only stories from the last N days")
    limit: int = Field(20, ge=1, le=200, description="Max stories")
