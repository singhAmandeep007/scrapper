"""Hermes plugin: the ``/harvester`` slash command.

Runs harvester jobs only when you ask, without the model in the loop: each
subcommand calls the harvester REST API directly and prints the result. The
plugin registers no agent tools, so Hermes never scrapes on its own.

    /harvester media https://www.lummi.ai/ cat in a hat --limit 4
    /harvester news Nvidia earnings --since-days 3
    /harvester job <id> --wait 60
    /harvester open <id>

Task flags are built from the service's live input schemas (``GET /v1/tasks``),
so they always match the server. "Next" hints come from the server's
``next_steps`` and are translated into /harvester subcommands here.

Config (in ``~/.hermes/.env``): ``HARVESTER_API_KEY`` (required),
``HARVESTER_URL`` (default ``http://127.0.0.1:8420``). Standard library only.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import shlex
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

DEFAULT_URL = "http://127.0.0.1:8420"
TASK_WAIT = 25  # seconds a task command waits before handing back a job id
READ_MAX = 3000

# Short subcommand -> task name, and which field free text after the URL fills.
TASK_ALIASES = {"media": "media-harvest", "crawl": "crawl", "extract": "extract", "news": "news", "learn": "site-learn"}
TEXT_FIELD = {"media-harvest": "query", "news": "query", "site-learn": "query", "extract": "instruction"}

ICONS = {"ok": "✔", "running": "…", "queued": "…", "error": "✗", "cancelled": "⊘"}

HELP = """\
/harvester <command> [args]   (runs only when you type it; the agent never calls harvester itself)

Tasks (start a job; waits up to --wait seconds, default 25, then gives you the job id):
  media <url> <what to find> [--limit N] [--kind image|video|audio] [--match order|keyword|hybrid|vision]
                             [--scan] [--site NAME] [--type FACET] [--max-pages N] [--max-depth N]
  crawl <url> [--vision]
  extract <url> <instruction>     (needs an LLM provider: --provider ollama)
  news <topic> [--since-days N] [--limit N] [--country US] [--region TEXT]
  learn <url> [what you will look for]

Jobs:
  job <id> [--wait N]      status, files, and what to do next
  jobs [N] [--status S] [--task T]
  files <id> [pattern]     e.g. files <id> 'media/*'
  read <id> <path> [--max N]
  open <id> [path]         open the job folder (or one file) on this Mac
  rerun <id> [--field value ...]   e.g. rerun <id> --limit 10 --scan
  cancel <id>

Other:
  sites     site adapters and login state (log in with: bin/scrapper login <site>)
  status    is the service reachable?
  help [task]   all flags for a task, e.g. help media"""

# =============================================================================
# Plugin entry point
# =============================================================================


def register(ctx) -> None:
    ctx.register_command(
        "harvester",
        handler=handle,
        description="Run harvester: media, crawl, extract, news, jobs, files",
        args_hint="<command> [args]",
    )


def handle(raw_args: str) -> str:
    """Dispatch ``/harvester <command> ...``; always returns printable text."""
    try:
        argv = shlex.split(raw_args or "")
    except ValueError as error:
        return f"Could not parse arguments: {error}"
    if not argv or argv[0] in ("help", "-h", "--help"):
        return _help(argv[1] if len(argv) > 1 else None)
    command, rest = argv[0].lower(), argv[1:]
    handler = COMMANDS.get(command)
    if handler is None and command in TASK_ALIASES.values():
        handler = _task_command({v: k for k, v in TASK_ALIASES.items()}[command])
    if handler is None:
        return f"Unknown command '{command}'.\n\n{HELP}"
    try:
        return handler(rest)
    except UsageError as error:
        return f"{error}\n(see /harvester help{' ' + command if command in TASK_ALIASES else ''})"
    except ServiceError as error:
        return str(error)


# =============================================================================
# Commands: tasks
# =============================================================================


def _task_command(alias: str) -> Callable[[list[str]], str]:
    task = TASK_ALIASES[alias]

    def run(argv: list[str]) -> str:
        parser = _task_parser(task)
        args = parser.parse_args(argv)
        body = {k: v for k, v in vars(args).items() if v is not None and k not in ("words", "wait")}
        text_field = TEXT_FIELD.get(task)
        if text_field and args.words and text_field not in body:
            body[text_field] = " ".join(args.words)
        elif args.words:
            raise UsageError(f"unexpected text: {' '.join(args.words)!r}")
        view = _api("POST", f"/v1/jobs/{task}", body=body, params={"wait": args.wait}, timeout=args.wait + 30)
        return _format_job(view)

    return run


def _task_parser(task: str) -> argparse.ArgumentParser:
    """Flags for ``task`` from its live JSON schema (url positional, free text after it)."""
    schema = _task_schemas()[task]
    props = schema.get("properties", {})
    parser = _Parser(prog=f"/harvester {_alias_of(task)}", add_help=False)
    if "url" in props:
        parser.add_argument("url", help=props["url"].get("description", ""))
    parser.add_argument("words", nargs="*", help=f"free text for --{TEXT_FIELD.get(task, 'query')}")
    for name, prop in props.items():
        if name == "url":
            continue
        prop = _non_null(prop)
        kind = prop.get("type")
        if kind == "object":
            continue  # e.g. extract's css_schema: use the CLI for that
        flag = "--" + name.replace("_", "-")
        help_text = prop.get("description", "")
        if kind == "boolean":
            parser.add_argument(flag, dest=name, action="store_true", default=None, help=help_text)
            continue
        kwargs: dict[str, Any] = {"dest": name, "default": None, "help": help_text}
        kwargs["type"] = {"integer": int, "number": float}.get(kind, str)
        if "enum" in prop:
            kwargs["choices"] = prop["enum"]
        parser.add_argument(flag, **kwargs)
    parser.add_argument("--wait", type=int, default=TASK_WAIT, help="seconds to wait for the result")
    return parser


# =============================================================================
# Commands: jobs and files
# =============================================================================


def _cmd_job(argv: list[str]) -> str:
    parser = _Parser(prog="/harvester job", add_help=False)
    parser.add_argument("id")
    parser.add_argument("--wait", type=int, default=0)
    args = parser.parse_args(argv)
    return _format_job(_api("GET", f"/v1/jobs/{args.id}", params={"wait": args.wait}, timeout=args.wait + 30))


def _cmd_jobs(argv: list[str]) -> str:
    parser = _Parser(prog="/harvester jobs", add_help=False)
    parser.add_argument("limit", nargs="?", type=int, default=10)
    parser.add_argument("--status")
    parser.add_argument("--task")
    args = parser.parse_args(argv)
    params = {"limit": args.limit, "status": args.status, "task": args.task}
    jobs = _api("GET", "/v1/jobs", params=params)
    if not jobs:
        return "No jobs yet."
    lines = [f"{ICONS.get(j['status'], '?')} {j['id']}  {j['status']}  {j.get('summary') or j.get('error') or ''}" for j in jobs]
    return "\n".join(lines + ["", "Details: /harvester job <id>"])


def _cmd_files(argv: list[str]) -> str:
    if not argv:
        raise UsageError("usage: /harvester files <id> [pattern]")
    job_id, pattern = argv[0], (argv[1] if len(argv) > 1 else "**/*")
    files = _api("GET", f"/v1/jobs/{job_id}/files", params={"pattern": pattern})
    if not files:
        return f"No files match {pattern!r}."
    lines = [f"  {f['path']:<28} {f['content_type']:<22} {_size(f['bytes']):>9}" for f in files]
    return "\n".join([f"{len(files)} file(s) in {job_id}:", *lines, "", f"Open the folder: /harvester open {job_id}"])


def _cmd_read(argv: list[str]) -> str:
    parser = _Parser(prog="/harvester read", add_help=False)
    parser.add_argument("id")
    parser.add_argument("path")
    parser.add_argument("--max", type=int, default=READ_MAX)
    args = parser.parse_args(argv)
    data = _api_bytes(f"/v1/jobs/{args.id}/files/{urllib.parse.quote(args.path)}")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return f"{args.path} is binary ({_size(len(data))}). Use: /harvester open {args.id} {args.path}"
    if len(text) > args.max:
        text = text[: args.max] + f"\n...[{len(text) - args.max} more chars; --max {len(text)} for all]"
    return text


def _cmd_open(argv: list[str]) -> str:
    if not argv:
        raise UsageError("usage: /harvester open <id> [path]")
    view = _api("GET", f"/v1/jobs/{argv[0]}")
    folder = Path(view["where"]["folder"])
    if not folder.exists():
        return (f"{folder} is not on this machine. If harvester runs in Docker, set "
                f"HARVEST_LOCAL_RUNS_DIR in the scrapper .env. Files are also at "
                f"{view['where']['files_url']}<path>")
    target = folder / argv[1] if len(argv) > 1 else folder
    if not target.exists():
        return f"No file {argv[1]!r} in that job. See: /harvester files {argv[0]}"
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    try:
        subprocess.run([opener, str(target)], check=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as error:
        return f"Could not open {target}: {error}"
    return f"Opened {target}"


def _cmd_rerun(argv: list[str]) -> str:
    if not argv:
        raise UsageError("usage: /harvester rerun <id> [--field value ...]")
    job_id, overrides, wait = argv[0], _parse_overrides(argv[1:]), TASK_WAIT
    if "wait" in overrides:
        wait = int(overrides.pop("wait"))
    view = _api("POST", f"/v1/jobs/{job_id}/rerun", body={"overrides": overrides}, params={"wait": wait}, timeout=wait + 30)
    return _format_job(view)


def _cmd_cancel(argv: list[str]) -> str:
    if not argv:
        raise UsageError("usage: /harvester cancel <id>")
    return _format_job(_api("POST", f"/v1/jobs/{argv[0]}/cancel"))


def _cmd_sites(argv: list[str]) -> str:
    lines = []
    for site in _api("GET", "/v1/sites"):
        login = "logged in" if site["authenticated"] else ("needs login" if site.get("login_url") else "public")
        lines.append(f"  {site['name']:<10} {login:<12} {', '.join(site['domains'][:2])}")
    return "\n".join(["Site adapters:", *lines, "", "Log in on this Mac: bin/scrapper login <site> (in the scrapper folder)"])


def _cmd_status(argv: list[str]) -> str:
    started = time.monotonic()
    health = _api("GET", "/healthz")
    ms = (time.monotonic() - started) * 1000
    key = "set" if os.getenv("HARVESTER_API_KEY") else "MISSING (add HARVESTER_API_KEY to ~/.hermes/.env)"
    return (f"harvester {health.get('version')} at {_base_url()} is up ({ms:.0f} ms); "
            f"active jobs: {health.get('active_jobs')}; browser: {'ok' if health.get('browser') else 'missing'}; "
            f"API key: {key}")


COMMANDS: dict[str, Callable[[list[str]], str]] = {
    **{alias: _task_command(alias) for alias in TASK_ALIASES},
    "job": _cmd_job,
    "jobs": _cmd_jobs,
    "files": _cmd_files,
    "read": _cmd_read,
    "open": _cmd_open,
    "rerun": _cmd_rerun,
    "cancel": _cmd_cancel,
    "sites": _cmd_sites,
    "status": _cmd_status,
}

# =============================================================================
# Formatting
# =============================================================================


def _format_job(view: dict[str, Any]) -> str:
    job_id, status = view["id"], view["status"]
    lines = [f"{ICONS.get(status, '?')} {view['task']} {job_id}: {status}"]
    if view.get("summary"):
        lines.append(view["summary"])
    if view.get("error"):
        lines.append(f"Error: {view['error']}")
    if view.get("where"):
        lines.append(f"Folder: {view['where']['folder']}")

    files = [*view.get("media", []), *view.get("extractions", [])]
    files += [p["markdown"] for p in view.get("pages", []) if "markdown" in p]
    if files:
        lines.append(f"Files ({len(files)}):")
        for ref in files[:15]:
            content_type = ref.get("content_type") or mimetypes.guess_type(ref["path"])[0] or ""
            meta = "  ".join(x for x in (content_type, _size(ref.get("bytes"))) if x)
            lines.append(f"  {ref['path']:<24} {meta}")
        if len(files) > 15:
            lines.append(f"  ... {len(files) - 15} more: /harvester files {job_id}")

    hints = [_translate(step, view) for step in view.get("next_steps", [])]
    if status in ("ok",) and files:
        hints.append((f"/harvester open {job_id}", "open the folder"))
    if hints:
        lines.append("Next:")
        for cmd, why in hints:
            lines += [f"  {cmd}", f"      {why}"]
    return "\n".join(lines)


def _translate(step: dict[str, Any], view: dict[str, Any]) -> tuple[str, str]:
    """A server next_step (named by MCP tool) as a /harvester command."""
    tool, args, why = step["tool"], step.get("arguments", {}), step.get("why", "")
    job_id = args.get("job_id", view["id"])
    if tool == "get_job":
        return f"/harvester job {job_id} --wait {args.get('wait_seconds', 60)}", why
    if tool == "read_file":
        return f"/harvester read {job_id} {args['path']}", why
    if tool == "view_media":
        media = view.get("media", [])
        index = args.get("index", 0)
        path = media[index]["path"] if index < len(media) else ""
        return f"/harvester open {job_id} {path}".rstrip(), why
    if tool == "list_files":
        return f"/harvester files {job_id} '{args.get('pattern', '**/*')}'", why
    if tool == "rerun_job":
        flags = " ".join(_flag(k, v) for k, v in (args.get("overrides") or {}).items())
        return f"/harvester rerun {job_id} {flags}".rstrip(), why
    if tool == "crawl":
        return f"/harvester crawl {shlex.quote(args['url'])}", why
    if tool == "list_sites":
        return "/harvester sites", why
    return f"{tool}({json.dumps(args)})", why


def _flag(key: str, value: Any) -> str:
    flag = "--" + key.replace("_", "-")
    if value is True:
        return flag
    return f"{flag} {shlex.quote(str(value))}"


def _help(topic: str | None) -> str:
    if not topic:
        return HELP
    task = TASK_ALIASES.get(topic, topic)
    if task not in TASK_ALIASES.values():
        return HELP
    try:
        return _task_parser(task).format_help()
    except ServiceError as error:
        return str(error)


def _size(n: int | None) -> str:
    if n is None:
        return ""
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return ""


# =============================================================================
# Service client
# =============================================================================


class ServiceError(Exception):
    pass


class UsageError(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    """argparse that raises instead of exiting the Hermes process."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(f"{self.prog}: {message}")

    def exit(self, status: int = 0, message: str | None = None) -> None:  # type: ignore[override]
        raise UsageError(message or self.prog)


_schema_cache: dict[str, Any] = {"at": 0.0, "tasks": None}


def _task_schemas() -> dict[str, dict[str, Any]]:
    """Input schemas by task name, cached for five minutes."""
    if _schema_cache["tasks"] is None or time.monotonic() - _schema_cache["at"] > 300:
        tasks = _api("GET", "/v1/tasks")
        _schema_cache.update(at=time.monotonic(), tasks={t["name"]: t["input_schema"] for t in tasks})
    return _schema_cache["tasks"]


def _base_url() -> str:
    return os.getenv("HARVESTER_URL", DEFAULT_URL).rstrip("/")


def _request(method: str, path: str, body: Any, params: dict[str, Any] | None, timeout: float):
    query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})
    url = f"{_base_url()}{path}{'?' + query if query else ''}"
    headers = {"Accept": "application/json"}
    if os.getenv("HARVESTER_API_KEY"):
        headers["Authorization"] = f"Bearer {os.environ['HARVESTER_API_KEY']}"
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as error:
        raise ServiceError(_http_error(error)) from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise ServiceError(
            f"harvester isn't reachable at {_base_url()} ({getattr(error, 'reason', error)}). "
            "Start it: run 'docker compose up -d' in the harvester project directory"
        ) from None


def _api(method: str, path: str, *, body: Any = None, params: dict[str, Any] | None = None, timeout: float = 30) -> Any:
    with _request(method, path, body, params, timeout) as response:
        payload = response.read()
    return json.loads(payload) if payload else None


def _api_bytes(path: str, timeout: float = 60) -> bytes:
    with _request("GET", path, None, None, timeout) as response:
        return response.read()


def _http_error(error: urllib.error.HTTPError) -> str:
    try:
        detail = json.loads(error.read() or b"{}").get("detail")
    except ValueError:
        detail = None
    if error.code == 401:
        return "harvester rejected the API key: set HARVESTER_API_KEY in ~/.hermes/.env to the scrapper .env's HARVEST_API_KEY"
    if error.code == 404:
        return f"Not found: {detail or error.reason}"
    if error.code == 422 and isinstance(detail, list):
        def where(loc: list) -> str:
            loc = loc[1:] if loc and loc[0] in ("body", "query", "path") else loc
            return ".".join(str(p) for p in loc) or "input"

        problems = "; ".join(f"{where(d.get('loc', []))}: {d.get('msg')}" for d in detail)
        return f"Invalid input: {problems}"
    return f"harvester error {error.code}: {detail or error.reason}"


# =============================================================================
# Utilities
# =============================================================================


def _alias_of(task: str) -> str:
    return next((alias for alias, name in TASK_ALIASES.items() if name == task), task)


def _non_null(prop: dict[str, Any]) -> dict[str, Any]:
    """The non-null branch of an ``anyOf: [X, null]`` schema, keeping its description."""
    for branch in prop.get("anyOf", []):
        if branch.get("type") != "null":
            return {**branch, **{k: v for k, v in prop.items() if k != "anyOf"}}
    return prop


def _parse_overrides(argv: list[str]) -> dict[str, Any]:
    """``--limit 10 --scan --match order`` -> ``{"limit": 10, "scan": True, "match": "order"}``."""
    out: dict[str, Any] = {}
    i = 0
    while i < len(argv):
        token = argv[i]
        if not token.startswith("--"):
            raise UsageError(f"expected --field, got {token!r}")
        key = token[2:].replace("-", "_")
        if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
            out[key] = _scalar(argv[i + 1])
            i += 2
        else:
            out[key] = True
            i += 1
    return out


def _scalar(text: str) -> Any:
    try:
        return json.loads(text)  # numbers, true/false
    except ValueError:
        return text
