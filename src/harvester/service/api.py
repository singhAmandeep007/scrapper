"""REST API (FastAPI) with the MCP endpoint mounted at ``/mcp``: one process, one port.

    POST   /v1/jobs/{task}            start a job (body = that task's input model)
    GET    /v1/jobs                   recent jobs
    GET    /v1/jobs/{id}              status + results (``?wait=30`` long-polls)
    POST   /v1/jobs/{id}/cancel       cancel a queued/running job
    POST   /v1/jobs/{id}/rerun        start a new job from this one's inputs (+ overrides)
    GET    /v1/jobs/{id}/files        list the job's files (``?pattern=media/*``)
    DELETE /v1/jobs/{id}              delete a finished job's folder
    GET    /v1/jobs/{id}/files/{path} download a produced file
    GET    /v1/tasks                  tasks + their input JSON schemas
    GET    /v1/sites                  site adapters + auth state
    PUT    /v1/sites/{name}/auth      upload a login session and/or secrets
    DELETE /v1/sites/{name}/auth      forget them
    GET    /healthz                   liveness (no auth)
    *      /mcp                       MCP over streamable HTTP

Every route except ``/healthz`` and the docs requires ``Authorization: Bearer
$HARVEST_API_KEY`` when a key is configured. Interactive docs: ``/docs``.

    app = create_app(Settings.load())
    uvicorn.run(app, host="127.0.0.1", port=8420)
"""

# No ``from __future__ import annotations``: the per-task routes are built in a
# loop and FastAPI must see each one's real body model, not a string.

import json
import os
import re
import secrets
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, Field, HttpUrl, ValidationError

from .. import __version__
from ..config import Settings
from ..doctor import browser_installed
from ..inputs import INPUTS, TaskInput
from ..models import TERMINAL_STATUSES, JobStatus
from ..sites import SITES
from .jobs import JobActive, JobManager, JobNotFound
from .mcp import build_mcp
from .mcp_results import next_steps
from .views import file_listing, job_view, request_base_url, sites_view

_PUBLIC_PATHS = frozenset({"/healthz", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"})
_SECRET_KEY = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_MAX_WAIT = 600

# =============================================================================
# Types
# =============================================================================


class RerunRequest(BaseModel):
    overrides: dict[str, Any] = Field(
        default_factory=dict, description="Fields to change, named as in the task's input, e.g. {\"limit\": 10}"
    )


class SiteAuthUpload(BaseModel):
    """Credentials for a site adapter. Anything omitted is left unchanged."""

    storage_state: dict[str, Any] | None = Field(
        None, description="Playwright storage_state ({cookies, origins}), e.g. from `harvest login` on another machine"
    )
    secrets: dict[str, str] | None = Field(
        None, description="Named secrets merged into the site's secrets: COOKIE (raw Cookie header), API_KEY, TOKEN, ..."
    )


# =============================================================================
# App factory
# =============================================================================


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.load()
    jobs = JobManager(settings)
    mcp_server = build_mcp(jobs, settings)
    # Host and token checks run app-wide in _Guard, so the MCP transport's own
    # localhost-only Host check is turned off (it would reject Docker hostnames).
    mcp_app = mcp_server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        jobs.recover()
        async with mcp_server.session_manager.run():
            yield
            await jobs.shutdown()

    app = FastAPI(
        title="harvester",
        version=__version__,
        description="Crawl, extract, fetch news, and harvest media from the web, including gated sites.",
        lifespan=lifespan,
    )
    app.state.jobs = jobs
    app.add_middleware(_Guard, api_key=settings.api_key, allowed_hosts=settings.allowed_hosts)
    app.router.routes.extend(mcp_app.routes)

    _job_routes(app, jobs, settings)
    _site_routes(app, settings)

    @app.get("/healthz", tags=["meta"])
    async def healthz() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "active_jobs": jobs.active_count,
            "browser": browser_installed() is not None,
        }

    @app.get("/v1/tasks", tags=["meta"])
    async def list_tasks() -> list[dict[str, Any]]:
        """Every task with its input JSON schema (the POST /v1/jobs/{task} body)."""
        return [
            {
                "name": name,
                "description": (INPUTS[name].__doc__ or "").strip(),
                "endpoint": f"/v1/jobs/{name}",
                "input_schema": INPUTS[name].model_json_schema(),
            }
            for name in INPUTS.names()
        ]

    return app


# =============================================================================
# API handlers: jobs
# =============================================================================


def _job_routes(app: FastAPI, jobs: JobManager, settings: Settings) -> None:
    def respond(job_id: str) -> JSONResponse:
        manifest = jobs.get(job_id)
        code = 200 if manifest.status in TERMINAL_STATUSES else 202
        view = job_view(manifest, settings)
        # Same suggestions MCP results carry (named by MCP tool); clients like
        # the Hermes /harvester plugin translate them into their own commands.
        view["next_steps"] = next_steps(view, settings)
        return JSONResponse(view, status_code=code)

    def lookup(job_id: str):
        try:
            return jobs.get(job_id)
        except JobNotFound:
            raise HTTPException(404, f"no job {job_id!r}") from None

    for task_name in INPUTS.names():
        _add_submit_route(app, task_name, INPUTS[task_name], jobs, respond)

    @app.get("/v1/jobs", tags=["jobs"])
    async def list_jobs(
        limit: int = Query(50, ge=1, le=500),
        status: JobStatus | None = None,
        task: str | None = None,
    ) -> list[dict[str, Any]]:
        return [job_view(m, settings, detail=False) for m in jobs.list_jobs(limit=limit, status=status, task=task)]

    @app.get("/v1/jobs/{job_id}", tags=["jobs"])
    async def get_job(job_id: str, wait: int = Query(0, ge=0, le=_MAX_WAIT, description="Long-poll seconds")):
        """Status and results. 202 while queued/running, 200 once finished."""
        lookup(job_id)
        await jobs.wait(job_id, wait)
        return respond(job_id)

    @app.post("/v1/jobs/{job_id}/cancel", tags=["jobs"])
    async def cancel_job(job_id: str):
        lookup(job_id)
        if jobs.cancel(job_id):
            await jobs.wait(job_id, 10)
        return respond(job_id)

    @app.post("/v1/jobs/{job_id}/rerun", tags=["jobs"], status_code=202)
    async def rerun_job(
        job_id: str,
        body: RerunRequest,
        wait: int = Query(0, ge=0, le=_MAX_WAIT, description="Hold the response up to N seconds for the result"),
        callback_url: HttpUrl | None = Query(None, description="POSTed the finished job"),
    ):
        """Start a new job with this job's inputs, changed by ``overrides``."""
        lookup(job_id)
        try:
            new_id = jobs.rerun(job_id, body.overrides, callback_url=str(callback_url) if callback_url else None)
        except ValidationError as error:
            raise HTTPException(422, error.errors(include_url=False)) from None
        await jobs.wait(new_id, wait)
        return respond(new_id)

    @app.get("/v1/jobs/{job_id}/files", tags=["jobs"])
    async def list_files(job_id: str, pattern: str = Query("**/*", description="Glob, e.g. 'media/*'")) -> list[dict[str, Any]]:
        """Every file in the job folder with its size, type, url, local_path and resource_uri."""
        lookup(job_id)
        try:
            return file_listing(jobs.job_dir(job_id), jobs.list_files(job_id, pattern), settings)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    @app.delete("/v1/jobs/{job_id}", tags=["jobs"], status_code=204)
    async def delete_job(job_id: str) -> None:
        lookup(job_id)
        try:
            jobs.delete(job_id)
        except JobActive:
            raise HTTPException(409, "job is still active; cancel it first") from None

    @app.get("/v1/jobs/{job_id}/files/{path:path}", tags=["jobs"])
    async def get_file(job_id: str, path: str) -> FileResponse:
        lookup(job_id)
        try:
            return FileResponse(jobs.job_file(job_id, path))
        except FileNotFoundError:
            raise HTTPException(404, f"no file {path!r} in job {job_id!r}") from None


def _add_submit_route(app: FastAPI, task_name: str, model: type[TaskInput], jobs: JobManager, respond) -> None:
    """``POST /v1/jobs/<task>`` with ``model`` as the typed request body."""

    async def submit(
        body: model,  # type: ignore[valid-type]
        wait: int = Query(0, ge=0, le=_MAX_WAIT, description="Hold the response up to N seconds for the result"),
        callback_url: HttpUrl | None = Query(None, description="POSTed the finished job (e.g. an n8n Wait-node resume URL)"),
    ):
        # Flow: validate (FastAPI, via the model) -> queue -> optionally wait -> respond.
        job_id = jobs.submit(body, callback_url=str(callback_url) if callback_url else None)
        await jobs.wait(job_id, wait)
        return respond(job_id)

    app.post(
        f"/v1/jobs/{task_name}",
        tags=["jobs"],
        summary=f"Start a {task_name} job",
        description=(model.__doc__ or "").strip() + "\n\nReturns 202 with the job while it runs, 200 once finished.",
        status_code=202,
        name=f"submit_{task_name.replace('-', '_')}",
    )(submit)


# =============================================================================
# API handlers: site credentials
# =============================================================================


def _site_routes(app: FastAPI, settings: Settings) -> None:
    def adapter_for(name: str):
        if name not in SITES:
            raise HTTPException(404, f"no site adapter {name!r}; see GET /v1/sites")
        return SITES.create(name)

    def site_entry(name: str) -> dict[str, Any]:
        return next(s for s in sites_view(settings) if s["name"] == name)

    @app.get("/v1/sites", tags=["sites"])
    async def list_sites() -> list[dict[str, Any]]:
        return sites_view(settings)

    @app.put("/v1/sites/{name}/auth", tags=["sites"])
    async def put_site_auth(name: str, body: SiteAuthUpload) -> dict[str, Any]:
        """Store a login session and/or secrets for a site (files under profiles/auth/, mode 0600)."""
        adapter = adapter_for(name)
        if body.storage_state is not None:
            if not isinstance(body.storage_state.get("cookies"), list):
                raise HTTPException(422, "storage_state must be a Playwright storage state with a 'cookies' list")
            _write_private(adapter.storage_state_path(settings), body.storage_state)
        if body.secrets:
            bad = [k for k in body.secrets if not _SECRET_KEY.match(k)]
            if bad:
                raise HTTPException(422, f"secret names must be UPPER_SNAKE_CASE: {bad}")
            merged = adapter.saved_secrets(settings) | body.secrets
            _write_private(adapter.secrets_path(settings), merged)
        return site_entry(name)

    @app.delete("/v1/sites/{name}/auth", tags=["sites"])
    async def delete_site_auth(name: str) -> dict[str, Any]:
        """Forget the saved session and secrets (env-var credentials are unaffected)."""
        adapter = adapter_for(name)
        for path in (adapter.storage_state_path(settings), adapter.secrets_path(settings)):
            path.unlink(missing_ok=True)
        return site_entry(name)


# =============================================================================
# Utilities
# =============================================================================


def _write_private(path: Path, data: Any) -> None:
    """Atomically write JSON readable only by this user (it holds live credentials)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class _Guard:
    """ASGI middleware: Host-header allowlist (DNS-rebinding guard) + bearer token,
    then records the caller's base URL for links in job views.

    Pure ASGI rather than BaseHTTPMiddleware so MCP's streamed responses pass
    through untouched."""

    def __init__(self, app, *, api_key: str | None, allowed_hosts: tuple[str, ...]) -> None:
        self.app = app
        self.api_key = api_key
        self.any_host = "*" in allowed_hosts
        self.allowed_hosts = {h.lower() for h in allowed_hosts}

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        if not self.any_host and _hostname(headers.get("host", "")) not in self.allowed_hosts:
            await _deny(send, 421, "host not allowed; add it to HARVEST_ALLOWED_HOSTS")
            return
        if self.api_key and scope["path"] not in _PUBLIC_PATHS:
            scheme, _, token = headers.get("authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not secrets.compare_digest(token.strip(), self.api_key):
                await _deny(send, 401, "missing or invalid bearer token", {"www-authenticate": "Bearer"})
                return
        # The Host header passed the allowlist, so it is safe to echo into links.
        if headers.get("host"):
            request_base_url.set(f"{scope.get('scheme', 'http')}://{headers['host']}")
        await self.app(scope, receive, send)


def _hostname(host_header: str) -> str:
    """``example:8420`` -> ``example``; ``[::1]:8420`` -> ``::1``."""
    host = host_header.strip().lower()
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


async def _deny(send, status: int, detail: str, extra: dict[str, str] | None = None) -> None:
    body = json.dumps({"detail": detail}).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    headers += [(k.encode(), v.encode()) for k, v in (extra or {}).items()]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
