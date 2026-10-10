"""MCP server for agents (Hermes, Claude, n8n's MCP Client node, ...).

Tools
  * one per registered task input (``crawl``, ``extract``, ``media_harvest``,
    ``news``, ``site_learn``), generated from ``harvester.inputs`` so their
    schemas match the REST API and CLI exactly
  * job tools: ``get_job``, ``list_jobs``, ``cancel_job``, ``rerun_job``
  * result tools: ``list_files``, ``read_file``, ``view_media``
  * ``list_sites`` (adapters + login state)
Task tools submit a job, wait up to ``wait_seconds``, and return the job: a
summary saying where every file is, resource links, and ``next_steps`` (see
``service.mcp_results``).

Resources
  * ``harvester://jobs``                        recent jobs
  * ``harvester://jobs/{job_id}``               one job's view
  * ``harvester://jobs/{job_id}/files/{+path}`` any produced file (text or binary)

Prompts: ready-made workflows, see ``service.mcp_prompts``.

Served two ways:
  * stdio:  ``harvest mcp`` (the client spawns the process)
  * HTTP:   ``/mcp`` on ``harvest serve`` (see ``service.api``)

    server = build_mcp(JobManager(settings), settings)
    await server.run_stdio_async()
"""

from __future__ import annotations

import asyncio
import base64
import functools
import inspect
import io
import json
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ResourceNotFoundError, ToolError
from mcp.types import ToolAnnotations
from mcp_types import CallToolResult, ImageContent, TextContent
from pydantic import Field, ValidationError

from .. import __version__
from ..config import Settings
from ..inputs import INPUTS, TaskInput
from ..models import JobStatus
from .jobs import JobActive, JobManager, JobNotFound
from .mcp_prompts import register_prompts
from .mcp_results import job_result
from .views import file_listing, guess_type, is_text_type, job_view, sites_view

_INSTRUCTIONS = """\
harvester crawls web pages, extracts structured data, fetches news, and finds and
downloads media (images, video, audio) matching a query, including from sites that
need a login (see list_sites).

Task tools start a job and wait up to wait_seconds. Every job result says where its
files are (a folder on this machine, an HTTP url, and harvester:// resource URIs)
and lists suggested next calls under "next_steps": follow them. If the status is
"queued" or "running", call get_job with a wait_seconds until it is "ok", "error"
or "cancelled". Use read_file for text outputs, view_media to look at an image,
list_files to browse a job folder, and rerun_job to retry with changed inputs."""

_READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
_MAX_WAIT = 600
_MAX_RESOURCE_BYTES = 25 * 1024 * 1024

WaitSeconds = Annotated[int, Field(ge=0, le=_MAX_WAIT, description="Wait up to this long for the job to finish")]

# =============================================================================
# Server factory
# =============================================================================


def build_mcp(jobs: JobManager, settings: Settings) -> MCPServer:
    """An MCP server whose tools, resources, and prompts drive ``jobs``."""
    server = MCPServer("harvester", instructions=_INSTRUCTIONS, version=__version__)
    _register_task_tools(server, jobs, settings)
    _register_job_tools(server, jobs, settings)
    _register_result_tools(server, jobs, settings)
    _register_resources(server, jobs, settings)
    register_prompts(server)
    return server


# =============================================================================
# Tools: tasks
# =============================================================================


def _register_task_tools(server: MCPServer, jobs: JobManager, settings: Settings) -> None:
    for task_name in INPUTS.names():
        model = INPUTS[task_name]
        server.add_tool(
            _expected_errors(_task_tool(model, jobs, settings)),
            name=task_name.replace("-", "_"),
            description=(
                f"{(model.__doc__ or task_name).strip()} Starts a job and returns its result: "
                "where the files are, plus suggested next calls."
            ),
            annotations=ToolAnnotations(readOnlyHint=False, openWorldHint=True),
        )


def _task_tool(model: type[TaskInput], jobs: JobManager, settings: Settings):
    """A tool function whose flat parameters are ``model``'s fields + ``wait_seconds``.

    The signature is synthesised so the MCP SDK derives the tool's JSON schema
    (types, defaults, descriptions, enums, bounds) from the input model."""

    async def tool(**kwargs: Any) -> CallToolResult:
        wait_seconds = kwargs.pop("wait_seconds", 60)
        task_input = model(**{k: v for k, v in kwargs.items() if v is not None})
        job_id = jobs.submit(task_input)
        await jobs.wait(job_id, wait_seconds)
        return job_result(job_view(jobs.get(job_id), settings), settings)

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
    params.append(inspect.Parameter("wait_seconds", inspect.Parameter.KEYWORD_ONLY, annotation=WaitSeconds, default=60))
    tool.__signature__ = inspect.Signature(params, return_annotation=CallToolResult)  # type: ignore[attr-defined]
    tool.__annotations__ = {p.name: p.annotation for p in params} | {"return": CallToolResult}
    tool.__name__ = model.task.replace("-", "_")
    return tool


# =============================================================================
# Tools: jobs
# =============================================================================


def _register_job_tools(server: MCPServer, jobs: JobManager, settings: Settings) -> None:
    async def get_job(job_id: str, wait_seconds: WaitSeconds = 0) -> CallToolResult:
        """A job's status and, once finished, where its results are and what to do next."""
        await jobs.wait(job_id, wait_seconds)
        return job_result(job_view(jobs.get(job_id), settings), settings)

    async def list_jobs(
        limit: Annotated[int, Field(ge=1, le=200)] = 20,
        status: JobStatus | None = None,
        task: Annotated[str | None, Field(description="Only this task, e.g. 'media-harvest'")] = None,
    ) -> list[dict[str, Any]]:
        """Recent jobs, newest first (id, task, status, summary)."""
        return [job_view(m, settings, detail=False) for m in jobs.list_jobs(limit=limit, status=status, task=task)]

    async def cancel_job(job_id: str) -> dict[str, Any]:
        """Cancel a queued or running job."""
        cancelled = jobs.cancel(job_id)
        await jobs.wait(job_id, 10)
        return {"cancelled": cancelled, **job_view(jobs.get(job_id), settings, detail=False)}

    async def rerun_job(
        job_id: str,
        overrides: Annotated[
            dict[str, Any] | None,
            Field(description="Fields to change, named as in the original task's tool, e.g. {'limit': 10, 'scan': true}"),
        ] = None,
        wait_seconds: WaitSeconds = 60,
    ) -> CallToolResult:
        """Run a past job again with the same inputs, optionally changing some of them."""
        new_id = jobs.rerun(job_id, overrides)
        await jobs.wait(new_id, wait_seconds)
        return job_result(job_view(jobs.get(new_id), settings), settings)

    async def list_sites() -> list[dict[str, Any]]:
        """Site adapters, their domains, and whether a login session/credentials are configured."""
        return sites_view(settings)

    server.add_tool(_expected_errors(get_job), annotations=_READ_ONLY)
    server.add_tool(_expected_errors(list_jobs), annotations=_READ_ONLY)
    server.add_tool(_expected_errors(cancel_job), annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
    server.add_tool(_expected_errors(rerun_job), annotations=ToolAnnotations(readOnlyHint=False, openWorldHint=True))
    server.add_tool(_expected_errors(list_sites), annotations=_READ_ONLY)


# =============================================================================
# Tools: results
# =============================================================================


def _register_result_tools(server: MCPServer, jobs: JobManager, settings: Settings) -> None:
    async def list_files(
        job_id: str,
        pattern: Annotated[str, Field(description="Glob inside the job folder, e.g. 'media/*' or 'pages/*.md'")] = "**/*",
    ) -> list[dict[str, Any]]:
        """Every file in a job folder: path, size, type, local_path, url, and resource_uri."""
        return file_listing(jobs.job_dir(job_id), jobs.list_files(job_id, pattern), settings)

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
            raise ValueError(f"{path} is binary; use view_media for images, or its url/local_path") from None
        return text if len(text) <= max_chars else text[:max_chars] + f"\n...[truncated, {len(text)} chars total]"

    async def view_media(
        job_id: str,
        index: Annotated[int, Field(ge=0, description="Position in the job's media list (0 = best match)")] = 0,
        max_size: Annotated[int, Field(ge=64, le=2048, description="Longest side of the returned preview, px")] = 768,
    ) -> CallToolResult:
        """Show a harvested image so you can check it matches the request (returns a preview)."""
        media = jobs.get(job_id).media
        if index >= len(media):
            raise ValueError(f"job has {len(media)} media item(s); index must be below that")
        item = media[index]
        content_type = item.content_type or guess_type(item.path)
        if not content_type.startswith("image/"):
            raise ValueError(
                f"media {index} is {content_type}, not an image; it can't be previewed. "
                f"Use its local_path or url from get_job instead."
            )
        data = await asyncio.to_thread(_thumbnail, jobs.job_file(job_id, item.path), max_size)
        caption = (
            f"media[{index}] {item.path} (score {item.candidate.match_score:.2f})\n"
            f"local_path: {job_view(jobs.get(job_id), settings)['media'][index]['local_path']}\n"
            f"source: {item.candidate.src}" + (f"\nalt: {item.candidate.alt}" if item.candidate.alt else "")
        )
        return CallToolResult(content=[
            TextContent(type="text", text=caption),
            ImageContent(type="image", data=base64.b64encode(data).decode(), mime_type="image/jpeg"),
        ])

    server.add_tool(_expected_errors(list_files), annotations=_READ_ONLY)
    server.add_tool(_expected_errors(read_file), annotations=_READ_ONLY)
    server.add_tool(_expected_errors(view_media), annotations=_READ_ONLY)


def _thumbnail(path: Path, max_size: int) -> bytes:
    """A JPEG preview no larger than ``max_size`` on its longest side."""
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(path) as image:
            image.thumbnail((max_size, max_size))
            out = io.BytesIO()
            image.convert("RGB").save(out, format="JPEG", quality=85)
            return out.getvalue()
    except UnidentifiedImageError:
        raise ValueError(f"{path.name} is not a readable image (SVG and some formats can't be previewed)") from None


# =============================================================================
# Resources
# =============================================================================


def _register_resources(server: MCPServer, jobs: JobManager, settings: Settings) -> None:
    @server.resource("harvester://jobs", name="jobs", mime_type="application/json", description="Recent jobs, newest first")
    def recent_jobs() -> str:
        return json.dumps([job_view(m, settings, detail=False) for m in jobs.list_jobs(limit=50)], indent=2)

    @server.resource(
        "harvester://jobs/{job_id}", name="job", mime_type="application/json",
        description="One job: status, results, and where its files are",
    )
    def job_resource(job_id: str) -> str:
        try:
            return json.dumps(job_view(jobs.get(job_id), settings), indent=2, default=str)
        except JobNotFound:
            raise ResourceNotFoundError(f"no job {job_id!r}") from None

    # One template covers every file type, so its declared type is generic; each
    # resource_link in a job result carries the file's real mime type and size.
    @server.resource(
        "harvester://jobs/{job_id}/files/{+path}", name="job-file", mime_type="application/octet-stream",
        description="A file a job produced: text for Markdown/JSON/logs, bytes for media",
    )
    def job_file_resource(job_id: str, path: str) -> str | bytes:
        try:
            target = jobs.job_file(job_id, path)
        except (JobNotFound, FileNotFoundError):
            raise ResourceNotFoundError(f"no file {path!r} in job {job_id!r}") from None
        if target.stat().st_size > _MAX_RESOURCE_BYTES:
            raise ResourceError(f"{path} is over 25 MB; fetch it from the job's url or local_path instead")
        return target.read_text(encoding="utf-8") if is_text_type(guess_type(path)) else target.read_bytes()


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
            raise ToolError(f"no file {error.args[0]!r} in that job; see list_files") from None
        except JobActive as error:
            raise ToolError(f"job {error.args[0]!r} is still active") from None
        except ValidationError as error:
            raise ToolError(_validation_message(error)) from None
        except ValueError as error:
            raise ToolError(str(error)) from None

    return wrapper


def _validation_message(error: ValidationError) -> str:
    """One readable line per problem, e.g. "limit: Input should be >= 1"."""
    return "; ".join(f"{'.'.join(map(str, e['loc'])) or 'input'}: {e['msg']}" for e in error.errors())
