"""The JSON shape a job is reported in, shared by REST responses, MCP tool
results, and completion callbacks.

Every produced file is listed with both a ``url`` (fetchable from other
containers/services through the REST API) and a ``local_path`` (usable directly
by a process on the same machine, e.g. an MCP client over stdio).

    view = job_view(manifest, settings)
    view["status"], view["media"][0]["url"]
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from ..config import Settings
from ..models import Manifest


def job_view(manifest: Manifest, settings: Settings, *, detail: bool = True) -> dict[str, Any]:
    """Summarise a manifest. ``detail=False`` omits per-file lists (for listings)."""
    job_id = manifest.task_id
    base = f"{settings.public_url.rstrip('/')}/v1/jobs/{job_id}"
    folder = (settings.runs_dir / job_id).resolve()

    def file_ref(rel: str) -> dict[str, str]:
        return {"path": rel, "url": f"{base}/files/{quote(rel)}", "local_path": str(folder / rel)}

    view: dict[str, Any] = {
        "id": job_id,
        "task": manifest.spec.task,
        "status": manifest.status,
        "origin": manifest.origin,
        "started_at": manifest.started_at,
        "finished_at": manifest.finished_at,
        "error": manifest.error,
        "summary": manifest.result.summary if manifest.result else None,
        "url": base,
    }
    if not detail:
        return view

    view["spec"] = manifest.spec.model_dump(exclude_defaults=True)
    view["data"] = manifest.result.data if manifest.result else {}
    view["stats"] = manifest.stats
    view["folder"] = str(folder)
    view["manifest"] = file_ref("manifest.json")
    view["log"] = file_ref("run.log")
    view["media"] = [
        {
            **file_ref(item.path),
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
    view["extractions"] = [file_ref(rel) for rel in manifest.extractions]
    view["pages"] = [
        {"url": page.url, "success": page.success, **({"markdown": file_ref(page.markdown_path)} if page.markdown_path else {})}
        for page in manifest.pages
    ]
    return view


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
