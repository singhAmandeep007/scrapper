"""The JSON shape a job is reported in, shared by REST responses, MCP tool
results, and completion callbacks.

Every produced file is listed three ways, so any caller can reach it:
  * ``url``          - over HTTP through the REST API (needs the bearer token)
  * ``local_path``   - directly on the host machine (MCP over stdio, Hermes on the host)
  * ``resource_uri`` - as an MCP resource (``harvester://jobs/<id>/files/<path>``)

    view = job_view(manifest, settings)
    view["status"], view["media"][0]["local_path"], view["where"]["folder"]
"""

from __future__ import annotations

import mimetypes
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..config import Settings
from ..models import Manifest

RESOURCE_SCHEME = "harvester"

# The base URL the current HTTP caller used (set per request by the API's guard
# middleware). Links then work for every caller: Hermes on the host gets
# 127.0.0.1 links, a container on the compose network gets harvester:<port>.
# Jobs inherit it at submit time, so completion callbacks use it too.
request_base_url: ContextVar[str | None] = ContextVar("request_base_url", default=None)

# =============================================================================
# Job view
# =============================================================================


def job_view(manifest: Manifest, settings: Settings, *, detail: bool = True) -> dict[str, Any]:
    """Summarise a manifest. ``detail=False`` omits per-file lists (for listings)."""
    job_id = manifest.task_id
    refs = FileRefs(job_id, settings)
    view: dict[str, Any] = {
        "id": job_id,
        "task": manifest.spec.task,
        "status": manifest.status,
        "origin": manifest.origin,
        "started_at": manifest.started_at,
        "finished_at": manifest.finished_at,
        "error": manifest.error,
        "summary": manifest.result.summary if manifest.result else None,
        "url": refs.job_url,
    }
    if not detail:
        return view

    view["spec"] = manifest.spec.model_dump(exclude_defaults=True)
    view["data"] = manifest.result.data if manifest.result else {}
    view["stats"] = manifest.stats
    view["where"] = refs.where()
    view["folder"] = view["where"]["folder"]
    view["manifest"] = refs.ref("manifest.json")
    view["log"] = refs.ref("run.log")
    view["media"] = [
        {
            **refs.ref(item.path),
            "kind": item.candidate.kind,
            "content_type": item.content_type,
            "bytes": item.bytes,
            "score": item.candidate.match_score,
            "source_url": item.candidate.src,
            "page_url": item.candidate.page_url,
            "alt": item.candidate.alt or None,
        }
        for item in manifest.media
    ]
    view["extractions"] = [refs.ref(rel) for rel in manifest.extractions]
    view["pages"] = [
        {"url": page.url, "success": page.success, **({"markdown": refs.ref(page.markdown_path)} if page.markdown_path else {})}
        for page in manifest.pages
    ]
    return view


class FileRefs:
    """Builds the url / local_path / resource_uri triple for files in one job."""

    def __init__(self, job_id: str, settings: Settings) -> None:
        self.job_id = job_id
        base_url = request_base_url.get() or settings.public_url
        self.job_url = f"{base_url.rstrip('/')}/v1/jobs/{job_id}"
        self.folder = (settings.local_runs_dir or settings.runs_dir.resolve()) / job_id

    def ref(self, rel: str) -> dict[str, str]:
        return {
            "path": rel,
            "url": f"{self.job_url}/files/{quote(rel)}",
            "local_path": str(self.folder / rel),
            "resource_uri": resource_uri(self.job_id, rel),
        }

    def where(self) -> dict[str, str]:
        """How to reach this job's files, as prefixes to append a relative path to."""
        return {
            "folder": str(self.folder),
            "files_url": f"{self.job_url}/files/",
            "resource_uri": resource_uri(self.job_id, ""),
        }


def file_listing(job_dir: Path, rels: list[str], settings: Settings) -> list[dict[str, Any]]:
    """Every file in ``rels`` with its references, size and guessed type."""
    refs = FileRefs(job_dir.name, settings)
    return [
        {**refs.ref(rel), "bytes": (job_dir / rel).stat().st_size, "content_type": guess_type(rel)}
        for rel in rels
    ]


# =============================================================================
# Sites
# =============================================================================


def sites_view(settings: Settings) -> list[dict[str, Any]]:
    """Every site adapter with its auth state. Never includes secret values."""
    from ..sites import SITES

    out: list[dict[str, Any]] = []
    for name in SITES.names():
        adapter = SITES.create(name)
        out.append({
            "name": name,
            "domains": list(adapter.domains),
            "default_kind": adapter.default_kind,
            "note": adapter.note or None,
            "login_url": adapter.login_url,
            "authenticated": adapter.auth(settings).any(),
            "secrets": sorted(adapter.saved_secrets(settings)),
        })
    out.append({
        "name": "generic", "domains": ["*"], "default_kind": None,
        "note": "Any other site: profiles/<domain>.json if present, else crawl from the URL.",
        "login_url": None, "authenticated": False, "secrets": [],
    })
    return out


# =============================================================================
# Utilities
# =============================================================================


def resource_uri(job_id: str, rel: str) -> str:
    return f"{RESOURCE_SCHEME}://jobs/{job_id}/files/{quote(rel)}"


def guess_type(rel: str) -> str:
    """MIME type from the extension (Markdown and JSON included)."""
    if rel.endswith(".md"):
        return "text/markdown"
    return mimetypes.guess_type(rel)[0] or "application/octet-stream"


def is_text_type(content_type: str) -> bool:
    return content_type.startswith("text/") or content_type in ("application/json", "application/xml")
