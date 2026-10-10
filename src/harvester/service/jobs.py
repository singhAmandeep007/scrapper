"""JobManager: runs submitted tasks in the background of a long-lived process.

A job *is* its task folder (``runs/<id>/``): status, spec, and results live in
``manifest.json``, so there is no database and anything (CLI, a file browser, a
restarted service) can read job state. The manager only adds what a server
needs on top: a concurrency limit, waiting, cancellation, completion callbacks,
and recovery of jobs a crash left half-done.

    jobs = JobManager(settings)
    jobs.recover()                                    # once, at startup
    job_id = jobs.submit(MediaHarvestInput(url=..., query="cats"))
    await jobs.wait(job_id, timeout=30)
    manifest = jobs.get(job_id)
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

import httpx

from ..config import Settings, resolve_spec
from ..context import RunContext
from ..inputs import INPUTS, TaskInput
from ..models import TERMINAL_STATUSES, Manifest
from .runner import execute, prepare
from .views import job_view

log = logging.getLogger("harvester.jobs")

# Task ids are slugs (see context.make_task_id); anything else is rejected
# before it can be joined onto a filesystem path.
_JOB_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,200}$")


class JobNotFound(KeyError):
    pass


class JobActive(RuntimeError):
    pass


class JobManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._slots = asyncio.Semaphore(settings.max_concurrent_jobs)
        self._active: dict[str, asyncio.Task[None]] = {}

    # =========================================================================
    # Lifecycle
    # =========================================================================

    def recover(self) -> int:
        """Mark service jobs left queued/running by a previous process as failed.

        CLI runs are left alone: they may still be running in a terminal."""
        recovered = 0
        for manifest in self.list_jobs(limit=None):
            if manifest.origin == "service" and manifest.status not in TERMINAL_STATUSES:
                manifest.status = "error"
                manifest.error = "interrupted: the service restarted before this job finished"
                manifest.finished_at = datetime.now(timezone.utc).isoformat()
                self._write_manifest(manifest)
                recovered += 1
        return recovered

    async def shutdown(self) -> None:
        """Cancel every active job and wait for each to record its status."""
        tasks = list(self._active.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # =========================================================================
    # Submit / wait / cancel
    # =========================================================================

    def submit(self, task_input: TaskInput, *, callback_url: str | None = None) -> str:
        """Queue a job and return its id immediately."""
        spec = resolve_spec(task_input.to_partial(), self.settings)
        ctx = prepare(spec, self.settings, echo=False, origin="service", status="queued")
        task = asyncio.create_task(self._run(ctx, callback_url), name=f"job:{ctx.task_id}")
        self._active[ctx.task_id] = task
        task.add_done_callback(lambda _t, job_id=ctx.task_id: self._active.pop(job_id, None))
        log.info("queued %s", ctx.task_id)
        return ctx.task_id

    def rerun(self, job_id: str, overrides: dict | None = None, *, callback_url: str | None = None) -> str:
        """Submit a new job with a past job's inputs, changed by ``overrides``.

        Raises pydantic.ValidationError if an override is not a field of that task."""
        spec = self.get(job_id).spec
        return self.submit(INPUTS[spec.task].from_spec(spec, overrides), callback_url=callback_url)

    async def _run(self, ctx: RunContext, callback_url: str | None) -> None:
        try:
            async with self._slots:
                result = await execute(ctx, timeout=self.settings.job_timeout)
            log.info("%s finished: %s", ctx.task_id, result.status)
        except asyncio.CancelledError:
            # Cancelled while still queued: execute() never ran, so record it here.
            if ctx.manifest.status not in TERMINAL_STATUSES:
                ctx.finish(status="cancelled", error="cancelled")
            log.info("%s cancelled", ctx.task_id)
            if callback_url:
                # This task is being torn down; deliver the callback from a new one.
                asyncio.get_running_loop().create_task(self._notify(callback_url, ctx.task_id))
            raise
        except Exception:  # noqa: BLE001 - a bug in the runner must not kill the server
            log.exception("%s crashed", ctx.task_id)
            if ctx.manifest.status not in TERMINAL_STATUSES:
                ctx.finish(status="error", error="internal error; see the service log")
        if callback_url:
            await self._notify(callback_url, ctx.task_id)

    async def wait(self, job_id: str, timeout: float) -> None:
        """Block until the job finishes or ``timeout`` seconds pass."""
        task = self._active.get(job_id)
        if task is not None and timeout > 0:
            await asyncio.wait({task}, timeout=timeout)

    def cancel(self, job_id: str) -> bool:
        """Cancel an active job. False if it already finished."""
        self.get(job_id)  # 404 for unknown ids
        task = self._active.get(job_id)
        if task is None:
            return False
        task.cancel()
        return True

    def is_active(self, job_id: str) -> bool:
        return job_id in self._active

    @property
    def active_count(self) -> int:
        return len(self._active)

    # =========================================================================
    # Read / delete (straight from disk)
    # =========================================================================

    def job_dir(self, job_id: str) -> Path:
        if not _JOB_ID.match(job_id):
            raise JobNotFound(job_id)
        path = self.settings.runs_dir / job_id
        if not (path / "manifest.json").is_file():
            raise JobNotFound(job_id)
        return path

    def job_file(self, job_id: str, rel: str) -> Path:
        """A file inside a job folder. Raises FileNotFoundError for anything
        missing or outside the folder (``..``, absolute paths, symlink escapes)."""
        root = self.job_dir(job_id).resolve()
        target = (root / rel).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise FileNotFoundError(rel)
        return target

    def list_files(self, job_id: str, pattern: str = "**/*", *, limit: int = 500) -> list[str]:
        """Relative paths of files in a job folder matching a glob, sorted.

        ``state/`` (crawl internals) is skipped unless the pattern names it."""
        if ".." in Path(pattern).parts or Path(pattern).is_absolute():
            raise ValueError("pattern must stay inside the job folder")
        root = self.job_dir(job_id)
        rels = sorted(
            str(path.relative_to(root)) for path in root.glob(pattern)
            if path.is_file() and not path.name.startswith(".")
        )
        if not pattern.startswith("state"):
            rels = [rel for rel in rels if not rel.startswith("state/")]
        return rels[:limit]

    def get(self, job_id: str) -> Manifest:
        path = self.job_dir(job_id) / "manifest.json"
        return Manifest.model_validate_json(path.read_text(encoding="utf-8"))

    def list_jobs(self, *, limit: int | None = 50, status: str | None = None, task: str | None = None) -> list[Manifest]:
        """Newest first. Unreadable folders are skipped, not fatal."""
        root = self.settings.runs_dir
        if not root.is_dir():
            return []
        paths = sorted(root.glob("*/manifest.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        out: list[Manifest] = []
        for path in paths:
            try:
                manifest = Manifest.model_validate_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if status and manifest.status != status:
                continue
            if task and manifest.spec.task != task:
                continue
            out.append(manifest)
            if limit is not None and len(out) >= limit:
                break
        return out

    def delete(self, job_id: str) -> None:
        """Remove a finished job's folder. Refuses while the job is active."""
        path = self.job_dir(job_id)
        if self.is_active(job_id):
            raise JobActive(job_id)
        shutil.rmtree(path)

    # =========================================================================
    # Utilities
    # =========================================================================

    def _write_manifest(self, manifest: Manifest) -> None:
        path = self.settings.runs_dir / manifest.task_id / "manifest.json"
        path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")

    async def _notify(self, url: str, job_id: str) -> None:
        """POST the finished job to ``url`` (e.g. an n8n Wait-node resume URL).

        Retries transient failures with backoff; never raises."""
        payload = job_view(self.get(job_id), self.settings)
        async with httpx.AsyncClient(timeout=30) as client:
            for attempt in range(1, self.settings.retries + 1):
                try:
                    response = await client.post(url, json=payload)
                    if response.status_code < 500:
                        log.info("%s callback -> %s (%s)", job_id, url, response.status_code)
                        return
                except httpx.HTTPError as error:
                    log.warning("%s callback attempt %d failed: %s", job_id, attempt, error)
                await asyncio.sleep(self.settings.retry_backoff**attempt)
        log.error("%s callback to %s gave up after %d attempts", job_id, url, self.settings.retries)
