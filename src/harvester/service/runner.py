"""Run one task to completion: the single execution path for CLI, REST and MCP.

``prepare`` creates the task folder and writes ``task.json`` + ``manifest.json``
up front (so a caller has a job id before any work happens); ``execute`` runs
the task and records the outcome in the manifest whatever happens: success,
failure, timeout, or cancellation.

    ctx = prepare(spec, settings)
    outcome = await execute(ctx)        # never raises for task errors
    print(outcome.status, outcome.summary)

``run_job`` is the two together.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import Settings
from ..context import RunContext
from ..models import JobOutcome, TaskSpec
from ..tasks import TASKS


@dataclass
class JobResult:
    """The outcome of one run, as every interface reports it."""

    task_id: str
    status: str  # ok | error | cancelled
    task_folder: Path
    summary: str | None = None
    error: str | None = None
    data: dict[str, Any] = field(default_factory=dict)


def prepare(
    spec: TaskSpec,
    settings: Settings,
    *,
    task_id: str | None = None,
    echo: bool = True,
    origin: str = "cli",
    status: str = "running",
) -> RunContext:
    """Create the task folder and persist the spec + an initial manifest."""
    TASKS[spec.task]  # fail fast on an unknown task, before creating a folder
    ctx = RunContext(spec, settings, task_id=task_id, echo=echo, origin=origin)
    ctx.manifest.status = status  # type: ignore[assignment]
    ctx.save()
    return ctx


async def execute(ctx: RunContext, *, timeout: float | None = None) -> JobResult:
    """Run the task in ``ctx`` and record the outcome. Task errors and timeouts
    become ``status="error"``; cancellation is recorded, then re-raised so the
    caller's task really ends."""
    if ctx.manifest.status != "running":
        ctx.set_status("running")
    task = TASKS.create(ctx.spec.task)
    try:
        result = await asyncio.wait_for(task.run(ctx), timeout=timeout)
    except asyncio.CancelledError:
        ctx.logger.error("cancelled")
        ctx.finish(status="cancelled", error="cancelled")
        raise
    except asyncio.TimeoutError:
        message = f"timed out after {timeout:.0f}s"
        ctx.logger.error(message)
        ctx.finish(status="error", error=message)
        return JobResult(ctx.task_id, "error", ctx.dir, error=message)
    except Exception as error:  # noqa: BLE001 - surface cleanly, record in manifest
        ctx.logger.error(str(error))
        ctx.finish(status="error", error=str(error))
        return JobResult(ctx.task_id, "error", ctx.dir, error=str(error))

    ctx.manifest.result = JobOutcome(summary=result.summary, data=result.data)
    ctx.finish(status="ok")
    return JobResult(ctx.task_id, "ok", ctx.dir, summary=result.summary, data=result.data)


async def run_job(
    spec: TaskSpec,
    settings: Settings,
    *,
    task_id: str | None = None,
    echo: bool = True,
) -> JobResult:
    """Prepare and execute in one call (the CLI path)."""
    return await execute(prepare(spec, settings, task_id=task_id, echo=echo))
