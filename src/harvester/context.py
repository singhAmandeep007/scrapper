"""RunContext — the task folder made programmable.

A task never decides *where* things go; it asks the context. This is the
"a job is a directory" invariant in code: ``runs/<task-id>/`` holds ``task.json``
(the re-runnable spec), ``run.log``, ``manifest.json``, and the ``pages/``,
``extractions/``, ``media/``, ``state/`` subdirectories. The context owns paths,
the logger, the resolved LLM provider, the crawl engine, and the manifest.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Settings
from .crawl.engine import CrawlEngine
from .llm import resolve as resolve_provider
from .llm.base import LLMProvider
from .logging import RunLogger
from .models import Manifest, TaskSpec


def _slugify(value: str, fallback: str = "task") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:40] or fallback


def _site_slug(domain: str) -> str:
    """The site's adapter name if one claims this domain, else its main label
    (``www.lummi.ai`` → ``lummi``, ``ncs.io`` → ``ncs``). Empty for url-less tasks."""
    if not domain:
        return ""
    from .sites import SITES

    for name in SITES.names():
        if domain in getattr(SITES[name], "domains", ()):
            return name
    labels = [p for p in domain.replace("www.", "").split(".") if p]
    return labels[0] if labels else ""


def make_task_id(spec: TaskSpec) -> str:
    """Human-readable, sortable, unique: ``<task>-<site>-<query>-<timestamp>``.

    The site name makes a folder self-identifying at a glance
    (``media-harvest-lummi-finance-…``, ``news-nvidia-earnings-…``). Empty parts
    (no site for query-only tasks) are dropped."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    parts = [spec.task, _site_slug(spec.domain())]
    if spec.query:
        parts.append(_slugify(spec.query))
    parts.append(stamp)
    return "-".join(p for p in parts if p)


def _unique_id(runs_dir: Path, base: str) -> str:
    """``base`` if its folder is free, else ``base-2``, ``base-3``, ..."""
    candidate, n = base, 1
    while (runs_dir / candidate).exists():
        n += 1
        candidate = f"{base}-{n}"
    return candidate


class RunContext:
    SUBDIRS = ("pages", "extractions", "media", "state")

    def __init__(
        self,
        spec: TaskSpec,
        settings: Settings,
        *,
        task_id: str | None = None,
        echo: bool = True,
        origin: str = "cli",
    ) -> None:
        self.spec = spec
        self.settings = settings
        # An explicit task_id re-uses its folder (``harvest run``); a fresh id
        # gets a numeric suffix if two identical jobs start in the same second.
        self.task_id = task_id or _unique_id(settings.runs_dir, make_task_id(spec))
        self.dir = settings.runs_dir / self.task_id
        for name in self.SUBDIRS:
            (self.dir / name).mkdir(parents=True, exist_ok=True)

        self.logger = RunLogger(self.dir / "run.log", echo=echo)
        # media/ doubles as the browser's download directory.
        self.engine = CrawlEngine(
            downloads_path=self.dir / "media",
            retries=settings.retries,
            backoff=settings.retry_backoff,
        )
        self.manifest = Manifest(task_id=self.task_id, spec=spec, origin=origin)

        # Providers are resolved lazily so tasks that don't need an LLM (the
        # zero-API-key path) never trip a missing-key error at construction.
        self._llm: LLMProvider | None = None
        self._vision: LLMProvider | None = None

    @property
    def llm(self) -> LLMProvider:
        if self._llm is None:
            self._llm = resolve_provider(self.spec.provider, self.spec.model, self.settings)
        return self._llm

    @property
    def vision(self) -> LLMProvider:
        if self._vision is None:
            self._vision = resolve_provider(
                self.spec.provider, self.spec.model, self.settings, vision=True
            )
        return self._vision

    # --- path + write helpers -------------------------------------------------
    def path(self, *parts: str) -> Path:
        return self.dir.joinpath(*parts)

    def write_text(self, rel: str, text: str) -> Path:
        target = self.path(rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    def write_json(self, rel: str, data: Any) -> Path:
        payload = data.model_dump() if hasattr(data, "model_dump") else data
        return self.write_text(rel, json.dumps(payload, indent=2, ensure_ascii=False))

    def rel(self, path: Path) -> str:
        """A task-folder-relative path string for storing in the manifest."""
        return str(path.relative_to(self.dir))

    # --- lifecycle ------------------------------------------------------------
    def save(self) -> None:
        """Persist the spec and manifest — safe to call repeatedly."""
        self.write_json("task.json", self.spec)
        self.write_json("manifest.json", self.manifest)

    def set_status(self, status: str) -> None:
        """Record a non-terminal status change (queued -> running) on disk."""
        self.manifest.status = status  # type: ignore[assignment]
        self.write_json("manifest.json", self.manifest)

    def finish(self, status: str = "ok", error: str | None = None) -> None:
        self.manifest.status = status  # type: ignore[assignment]
        self.manifest.error = error
        self.manifest.finished_at = datetime.now(timezone.utc).isoformat()
        self.save()
        self.logger.close()
