"""The command-line surface: one subcommand per registered task input, plus
``run``, ``doctor``, ``sites``, ``login``, ``serve`` (REST + MCP over HTTP) and
``mcp`` (MCP over stdio).

Task subcommands are generated from ``harvester.inputs``, the same models the
REST API and MCP tools use, so a flag here always means the same thing there.
The CLI's only jobs are: parse args into a task input, resolve it against env
defaults (``config.resolve_spec``), and hand off to ``service.runner``.

    harvest media-harvest https://ncs.io/music --query electronic --limit 3
    harvest --json news --query "Nvidia earnings"
    harvest serve            # http://127.0.0.1:8420/docs and /mcp
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .config import Settings, local_url, resolve_spec
from .inputs import INPUTS, TaskInput
from .models import TaskSpec
from .service.runner import JobResult, run_job

# Flags that exist only on the CLI because they touch the local filesystem
# (the API must never read or write arbitrary server paths).
_CLI_EXTRAS: dict[str, list[tuple[str, dict[str, Any]]]] = {
    "crawl": [("--output", {"type": Path, "help": "Also write the Markdown to this file"})],
    "extract": [("--schema", {"type": Path, "help": "Path to a Crawl4AI CSS schema JSON (no LLM)"})],
}

# =============================================================================
# Parser
# =============================================================================


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="harvest", description="Modular web harvesting on Crawl4AI.")
    parser.add_argument(
        "--json", action="store_true", dest="json_output",
        help="Emit machine-readable JSON to stdout (for piping to other tools)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    for name in INPUTS.names():
        model = INPUTS[name]
        p = sub.add_parser(name, help=(model.__doc__ or name).strip().splitlines()[0])
        _add_model_arguments(p, model)
        for flag, kwargs in _CLI_EXTRAS.get(name, []):
            p.add_argument(flag, **kwargs)

    p_run = sub.add_parser("run", help="Re-run a saved runs/<id>/task.json")
    p_run.add_argument("spec", type=Path, help="Path to a task.json")

    sub.add_parser("doctor", help="Check environment, providers, and the browser runtime")
    sub.add_parser("sites", help="List available site adapters (selectable with --site)")

    p_login = sub.add_parser("login", help="Log in to a gated site (visible browser) and save the session")
    p_login.add_argument("site", help="Site adapter name, e.g. pixverse | kling")
    p_login.add_argument("--url", help="Override the login URL")
    p_login.add_argument("--auto", action="store_true", help="Autofill email/password from .env before handing over")
    p_login.add_argument("--headless", action="store_true", help="Unattended attempt (no visible window); pair with --wait")
    p_login.add_argument("--wait", type=int, default=0, help="Seconds to poll for login success instead of waiting for Enter")

    p_serve = sub.add_parser("serve", help="Run the REST API + MCP-over-HTTP service")
    p_serve.add_argument("--host", help="Bind address (default: HARVEST_HOST or 127.0.0.1)")
    p_serve.add_argument("--port", type=int, help="Port (default: HARVEST_PORT or 8420)")

    sub.add_parser("mcp", help="Run the MCP server over stdio (for agents that spawn it)")
    return parser


def _add_model_arguments(parser: argparse.ArgumentParser, model: type[TaskInput]) -> None:
    """One argparse argument per input field, typed from its JSON schema.

    ``url`` is positional; booleans are ``store_true`` flags; enums become
    ``choices``. Object-typed fields are skipped (CLI extras cover them). Every
    default is None so only flags the user actually set reach the model, which
    then applies its own defaults."""
    properties = model.model_json_schema()["properties"]
    for name, field in model.model_fields.items():
        prop = _non_null(properties[name])
        kind = prop.get("type")
        if kind == "object":
            continue
        help_text = field.description or ""
        if name == "url":
            parser.add_argument("url", help=help_text)
            continue
        flag = "--" + name.replace("_", "-")
        if kind == "boolean":
            parser.add_argument(flag, action="store_true", default=None, help=help_text)
            continue
        kwargs: dict[str, Any] = {"dest": name, "default": None, "help": help_text}
        kwargs["type"] = {"integer": int, "number": float}.get(kind, str)
        if "enum" in prop:
            kwargs["choices"] = prop["enum"]
        if field.is_required():
            kwargs["required"] = True
        elif field.default is not None:
            kwargs["help"] = f"{help_text} (default: {field.default})"
        parser.add_argument(flag, **kwargs)


def _non_null(prop: dict[str, Any]) -> dict[str, Any]:
    """The non-null branch of an ``anyOf: [X, null]`` (Optional) schema."""
    for branch in prop.get("anyOf", []):
        if branch.get("type") != "null":
            return {**branch, **{k: v for k, v in prop.items() if k != "anyOf"}}
    return prop


# =============================================================================
# Args -> spec
# =============================================================================


def _input_from_args(args: argparse.Namespace) -> TaskInput:
    model = INPUTS[args.command]
    values = {name: getattr(args, name) for name in model.model_fields if getattr(args, name, None) is not None}
    if getattr(args, "schema", None):  # extract --schema <file>: embed it in the spec
        values["css_schema"] = json.loads(args.schema.read_text(encoding="utf-8"))
    return model(**values)


def _spec_from_args(args: argparse.Namespace, settings: Settings) -> TaskSpec:
    partial = _input_from_args(args).to_partial()
    if getattr(args, "output", None):
        partial.setdefault("options", {})["output"] = str(args.output)
    return resolve_spec(partial, settings)


# =============================================================================
# Output
# =============================================================================


def _report(result: JobResult, *, json_output: bool) -> None:
    """Print a finished run. Exits non-zero on failure."""
    if json_output:
        payload: dict[str, Any] = {
            "id": result.task_id,
            "status": result.status,
            "summary": result.summary,
            "error": result.error,
            "task_folder": str(result.task_folder),
            "manifest": str(result.task_folder / "manifest.json"),
            **result.data,
        }
        print(json.dumps(payload, indent=2, default=str))
    if result.status != "ok":
        raise SystemExit(f"Error: {result.error}")
    if json_output:
        return
    print(f"\n✔ {result.summary}")
    print(f"  task folder: {result.task_folder}")
    if result.data.get("preview"):
        print("\n" + result.data["preview"][:2000])
    if result.data.get("extraction"):
        _print_json(result.data["extraction"])


def _print_json(text: str) -> None:
    print("\nStructured extraction:")
    try:
        print(json.dumps(json.loads(text), indent=2))
    except (json.JSONDecodeError, TypeError):
        print(text)


def _print_sites(settings: Settings, json_out: bool) -> None:
    from .service.views import sites_view

    sites = sites_view(settings)
    if json_out:
        print(json.dumps(sites, indent=2))
        return
    print("Available site adapters (force with --site <name>):\n")
    for site in sites:
        domains = ", ".join(site["domains"]) or "-"
        auth = "  [logged in]" if site["authenticated"] else ""
        print(f"  {site['name']:10} [{domains}]  kind={site['default_kind'] or 'auto'}{auth}")
        if site["note"]:
            print(f"             {site['note']}")


# =============================================================================
# Service commands
# =============================================================================


def _serve(settings: Settings, host: str | None, port: int | None) -> None:
    import uvicorn

    from .service.api import create_app

    settings.host = host or settings.host
    settings.port = port or settings.port
    if settings.host not in ("127.0.0.1", "localhost", "::1") and not settings.api_key:
        raise SystemExit(
            f"Refusing to bind {settings.host} without HARVEST_API_KEY: anything that can reach "
            "this port could drive a browser and read your site sessions. Set HARVEST_API_KEY "
            "(e.g. `openssl rand -hex 32`) or bind 127.0.0.1."
        )
    if host or port:  # keep file links pointing at the address actually bound
        settings.public_url = local_url(settings.host, str(settings.port))
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info")


def _mcp_stdio(settings: Settings) -> None:
    from .service.jobs import JobManager
    from .service.mcp import build_mcp

    async def main() -> None:
        jobs = JobManager(settings)
        jobs.recover()
        try:
            await build_mcp(jobs, settings).run_stdio_async()
        finally:
            await jobs.shutdown()

    asyncio.run(main())


# =============================================================================
# Entry point
# =============================================================================


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    settings = Settings.load()
    json_out = getattr(args, "json_output", False)

    if args.command == "doctor":
        from .doctor import run_doctor

        raise SystemExit(run_doctor(settings))

    if args.command == "sites":
        _print_sites(settings, json_out)
        return

    if args.command == "login":
        from .login import run_login

        raise SystemExit(run_login(
            args.site, settings, url=args.url,
            auto=args.auto, headless=args.headless, wait=args.wait,
        ))

    if args.command == "serve":
        _serve(settings, args.host, args.port)
        return

    if args.command == "mcp":
        _mcp_stdio(settings)
        return

    if args.command == "run":
        spec = TaskSpec.model_validate_json(args.spec.read_text(encoding="utf-8"))
        task_id = args.spec.parent.name
    else:
        try:
            spec = _spec_from_args(args, settings)
        except ValidationError as error:
            print(f"harvest {args.command}: invalid arguments\n{error}", file=sys.stderr)
            raise SystemExit(2) from None
        task_id = None

    result = asyncio.run(run_job(spec, settings, task_id=task_id, echo=not json_out))
    _report(result, json_output=json_out)
