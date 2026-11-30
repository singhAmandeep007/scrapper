"""How MCP tools report a job: where its results are, and what to call next.

A job result is a ``CallToolResult`` carrying:
  * a readable summary: status, the job folder, each produced file with its
    location, and the suggested next calls (many clients pass only this text
    to the model)
  * the full job view as JSON text and as ``structured_content``
  * one MCP ``resource_link`` per produced file, readable through the
    ``harvester://jobs/<id>/files/<path>`` resource

``next_steps`` are concrete tool calls (name + arguments + why) an agent can
make as-is: poll a running job, read a page, look at an image, log in to a
gated site, or retry with a wider search.

    result = job_result(job_view(manifest, settings), settings)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from mcp_types import CallToolResult, ResourceLink, TextContent

from ..config import Settings
from ..sites import resolve as resolve_site
from .views import guess_type

_MAX_LINKS = 100
_MAX_LISTED = 25

# =============================================================================
# Result building
# =============================================================================


def job_result(view: dict[str, Any], settings: Settings) -> CallToolResult:
    """The MCP result for one job view (as returned by ``job_view(detail=True)``)."""
    view = {**view, "next_steps": next_steps(view, settings)}
    content: list[Any] = [
        TextContent(type="text", text=_summary_text(view)),
        TextContent(type="text", text=json.dumps(view, indent=2, default=str)),
    ]
    content += [_link(ref) for ref in _produced_files(view)[:_MAX_LINKS]]
    # A failed *job* is still a successful tool call: the status says "error".
    return CallToolResult(content=content, structured_content=view)


def _produced_files(view: dict[str, Any]) -> list[dict[str, Any]]:
    """Every file worth pointing at, most useful first."""
    files = [*view.get("media", []), *view.get("extractions", [])]
    files += [page["markdown"] for page in view.get("pages", []) if "markdown" in page]
    if view.get("manifest"):
        files.append(view["manifest"])
    return files


def _link(ref: dict[str, Any]) -> ResourceLink:
    description = ref.get("alt") or (f"match score {ref['score']:.2f}" if "score" in ref else None)
    return ResourceLink(
        type="resource_link",
        name=ref["path"],
        uri=ref["resource_uri"],
        mime_type=ref.get("content_type") or guess_type(ref["path"]),
        size=ref.get("bytes"),
        description=description,
    )


def _summary_text(view: dict[str, Any]) -> str:
    lines = [f"{view['task']} job {view['id']}: {view['status']}"]
    if view.get("summary"):
        lines.append(view["summary"])
    if view.get("error"):
        lines.append(f"Error: {view['error']}")

    where = view["where"]
    lines += [
        "",
        "Where the results are:",
        f"  folder on this machine: {where['folder']}",
        f"  over HTTP (Bearer token): {where['files_url']}<path>",
        f"  as MCP resources: {where['resource_uri']}<path>",
    ]

    files = _produced_files(view)
    if files:
        lines += ["", f"Files ({len(files)}):"]
        for ref in files[:_MAX_LISTED]:
            meta = ", ".join(x for x in (ref.get("content_type"), _size(ref.get("bytes"))) if x)
            lines.append(f"  {ref['path']}{f' ({meta})' if meta else ''}: {ref['local_path']}")
        if len(files) > _MAX_LISTED:
            lines.append(f"  ... {len(files) - _MAX_LISTED} more; call list_files(job_id={view['id']!r})")

    if view["next_steps"]:
        lines += ["", "Suggested next calls:"]
        for step in view["next_steps"]:
            args = ", ".join(f"{k}={v!r}" for k, v in step["arguments"].items())
            lines.append(f"  - {step['tool']}({args}): {step['why']}")
    return "\n".join(lines)


def _size(n: int | None) -> str | None:
    if n is None:
        return None
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return None


# =============================================================================
# Next steps
# =============================================================================


def next_steps(view: dict[str, Any], settings: Settings) -> list[dict[str, Any]]:
    """Concrete follow-up tool calls for a job, given its state and outputs."""
    job_id, status, task = view["id"], view["status"], view["task"]
    steps: list[dict[str, Any]] = []

    def add(tool: str, why: str, **arguments: Any) -> None:
        steps.append({"tool": tool, "arguments": arguments, "why": why})

    if status in ("queued", "running"):
        add("get_job", "the job is still running; this waits for it to finish", job_id=job_id, wait_seconds=120)
        return steps

    gated = _gated_site_without_login(view, settings)
    if gated:
        add("list_sites", f"'{gated}' needs a login; ask the user to run `bin/scrapper login {gated}`, then rerun")
    if status in ("error", "cancelled"):
        add("read_file", "see what happened, step by step", job_id=job_id, path="run.log")
        if not gated:
            add("rerun_job", "retry with the same inputs (pass overrides to change any field)", job_id=job_id)
        return steps

    media = view.get("media", [])
    images = [i for i, m in enumerate(media) if (m.get("content_type") or "").startswith("image/")]
    if images:
        add("view_media", "look at the top-ranked image to check it matches the request", job_id=job_id, index=images[0])
    if task == "media-harvest" and not media and not gated:
        spec = view.get("spec", {})
        overrides: dict[str, Any] = {"scan": True, "max_pages": max(2 * int(spec.get("max_pages", 20)), 10)}
        if spec.get("match", "keyword") == "keyword":
            overrides["match"] = "order"
        add("rerun_job", "nothing matched: scroll lazy pages, crawl wider, and rank by page order", job_id=job_id, overrides=overrides)
    if len(media) > 1:
        add("list_files", "browse every downloaded file with its size and location", job_id=job_id, pattern="media/*")

    for ref in view.get("extractions", [])[:1]:
        add("read_file", "read the extracted data", job_id=job_id, path=ref["path"])
    pages = [p["markdown"] for p in view.get("pages", []) if "markdown" in p]
    if pages and task in ("crawl", "extract", "site-learn"):
        add("read_file", "read the page as Markdown", job_id=job_id, path=pages[0]["path"])
    if task == "news":
        story = _top_story(settings.runs_dir / job_id / "news.json")
        if story:
            add("crawl", f"read the top story: {story['title'][:80]}", url=story["url"])
    return steps


def _gated_site_without_login(view: dict[str, Any], settings: Settings) -> str | None:
    """The adapter name if this job targeted a login-gated site with no session."""
    spec = view.get("spec", {})
    url = spec.get("url") or ""
    if not url:
        return None
    try:
        adapter = resolve_site(urlparse(url).netloc, force=(spec.get("options") or {}).get("site"))
    except KeyError:
        return None
    if adapter.login_url and not adapter.auth(settings).any():
        return adapter.name
    return None


def _top_story(path: Path) -> dict[str, Any] | None:
    # Read through runs_dir, not local_path: in Docker local_path is a host path.
    try:
        with open(path, encoding="utf-8") as fh:
            stories = json.load(fh)
    except (OSError, ValueError):
        return None
    return stories[0] if stories and stories[0].get("url") else None
