"""MCP tools for agents (Hermes, Claude, n8n's MCP Client node, ...).

One tool per registered task input (``crawl``, ``extract``, ``media_harvest``,
``news``, ``site_learn``), generated from ``harvester.inputs`` so the tool
schemas match the REST API and CLI exactly, plus job tools to poll, read, and
cancel. A task tool submits a job, waits up to ``wait_seconds``, and returns the
job view: finished results, or a ``running`` status to poll with ``get_job``.

Served two ways:
  * stdio:  ``harvest mcp`` (the client spawns the process)
  * HTTP:   ``/mcp`` on ``harvest serve`` (see ``service.api``)

    server = build_mcp(JobManager(settings), settings)
    await server.run_stdio_async()
"""

from __future__ import annotations

import functools
import inspect
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .. import __version__
from ..config import Settings
from ..inputs import INPUTS, TaskInput
from ..models import JobStatus
from .jobs import JobActive, JobManager, JobNotFound
from .views import job_view, sites_view

_INSTRUCTIONS = """\
harvester crawls web pages, extracts structured data, fetches news, and finds and
downloads media (images, video, audio) matching a query, including from sites that
need a login (see list_sites). Task tools start a job and wait up to wait_seconds;
if the result says status "queued" or "running", call get_job with its id (and a
wait_seconds) until status is "ok", "error" or "cancelled". Downloaded files are
listed under "media" with a local_path (same machine) and a url (HTTP). Use
read_file to read text outputs such as page Markdown or extraction JSON."""

_READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
_MAX_WAIT = 600

# =============================================================================
# Server factory
# =============================================================================


def build_mcp(jobs: JobManager, settings: Settings) -> MCPServer:
    """An MCP server whose tools drive ``jobs``."""
    server = MCPServer("harvester", instructions=_INSTRUCTIONS, version=__version__)
    for task_name in INPUTS.names():
        model = INPUTS[task_name]
        server.add_tool(
            _expected_errors(_task_tool(model, jobs, settings)),
            name=task_name.replace("-", "_"),
            description=f"{(model.__doc__ or task_name).strip()} Starts a job; returns its result or status.",
            annotations=ToolAnnotations(readOnlyHint=False, openWorldHint=True),
        )

    async def get_job(
        job_id: str,
        wait_seconds: Annotated[int, Field(ge=0, le=_MAX_WAIT, description="Wait up to this long for it to finish")] = 0,
    ) -> dict[str, Any]:
        """A job's status and, once finished, its results (files, data, errors)."""
        await jobs.wait(job_id, wait_seconds)
        return job_view(jobs.get(job_id), settings)

    async def list_jobs(
        limit: Annotated[int, Field(ge=1, le=200)] = 20,
        status: JobStatus | None = None,
    ) -> list[dict[str, Any]]:
        """Recent jobs, newest first."""
        return [job_view(m, settings, detail=False) for m in jobs.list_jobs(limit=limit, status=status)]

    async def cancel_job(job_id: str) -> dict[str, Any]:
        """Cancel a queued or running job."""
        cancelled = jobs.cancel(job_id)
        await jobs.wait(job_id, 10)
        return {"cancelled": cancelled, **job_view(jobs.get(job_id), settings, detail=False)}

    async def read_file(
        job_id: str,
        path: Annotated[str, Field(description="Path inside the job folder, e.g. 'pages/000.md' or 'news.json'")],
        max_chars: Annotated[int, Field(ge=1, le=500_000)] = 50_000,
    ) -> str:
        """Read a text file a job produced (Markdown, JSON, run.log)."""
        target = jobs.job_file(job_id, path)
        try:
            text = target.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raise ValueError(f"{path} is binary; fetch it from the job's file url instead") from None
        return text if len(text) <= max_chars else text[:max_chars] + f"\n...[truncated, {len(text)} chars total]"

    async def list_sites() -> list[dict[str, Any]]:
        """Site adapters, their domains, and whether a login session/credentials are configured."""
        return sites_view(settings)

    server.add_tool(_expected_errors(get_job), annotations=_READ_ONLY)
    server.add_tool(_expected_errors(list_jobs), annotations=_READ_ONLY)
    server.add_tool(_expected_errors(cancel_job), annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
    server.add_tool(_expected_errors(read_file), annotations=_READ_ONLY)
    server.add_tool(_expected_errors(list_sites), annotations=_READ_ONLY)
    return server


# =============================================================================
# Utilities
# =============================================================================


def _expected_errors(fn):
    """Turn caller mistakes (unknown job, missing file, bad value) into ToolErrors,
    whose message reaches the agent; anything else stays an opaque server crash."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return await fn(*args, **kwargs)
        except JobNotFound as error:
            raise ToolError(f"no job {error.args[0]!r}; see list_jobs") from None
        except FileNotFoundError as error:
            raise ToolError(f"no file {error.args[0]!r} in that job") from None
        except JobActive as error:
            raise ToolError(f"job {error.args[0]!r} is still active") from None
        except ValueError as error:  # includes pydantic.ValidationError
            raise ToolError(str(error)) from None

    return wrapper


def _task_tool(model: type[TaskInput], jobs: JobManager, settings: Settings):
    """A tool function whose flat parameters are ``model``'s fields + ``wait_seconds``.

    The signature is synthesised so the MCP SDK derives the tool's JSON schema
    (types, defaults, descriptions, enums) from the input model."""

    async def tool(**kwargs: Any) -> dict[str, Any]:
        wait_seconds = kwargs.pop("wait_seconds", 60)
        task_input = model(**{k: v for k, v in kwargs.items() if v is not None})
        job_id = jobs.submit(task_input)
        await jobs.wait(job_id, wait_seconds)
        return job_view(jobs.get(job_id), settings)

    # Task-specific fields first; the shared LLM knobs last.
    fields = sorted(model.model_fields.items(), key=lambda item: item[0] in ("provider", "model"))
    params = [
        inspect.Parameter(
            name,
            inspect.Parameter.KEYWORD_ONLY,
            # field.metadata carries the constraints (ge/le) into the tool schema.
            annotation=Annotated[(field.annotation, *field.metadata, Field(description=field.description))],
            default=inspect.Parameter.empty if field.is_required() else field.default,
        )
        for name, field in fields
    ]
    params.append(inspect.Parameter(
        "wait_seconds",
        inspect.Parameter.KEYWORD_ONLY,
        annotation=Annotated[int, Field(ge=0, le=_MAX_WAIT, description="Wait up to this long before returning a running job")],
        default=60,
    ))
    tool.__signature__ = inspect.Signature(params, return_annotation=dict[str, Any])  # type: ignore[attr-defined]
    tool.__annotations__ = {p.name: p.annotation for p in params} | {"return": dict[str, Any]}
    tool.__name__ = model.task.replace("-", "_")
    return tool
