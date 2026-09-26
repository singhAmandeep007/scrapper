"""The command-line surface — one subcommand per registered task, plus ``doctor``
and ``run``.

The CLI's only jobs are: parse args into a partial spec dict, resolve it against
env defaults (``config.resolve_spec``), build a ``RunContext`` (which creates the
task folder), and hand off to the task. It stays deliberately thin so behaviour
lives in tasks, not in argument plumbing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from .config import Settings, resolve_spec
from .context import RunContext
from .models import TaskSpec
from .tasks import TASKS


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="harvest", description="Modular web harvesting on Crawl4AI.")
    parser.add_argument(
        "--json", action="store_true", dest="json_output",
        help="Emit machine-readable JSON to stdout (for piping to other tools)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_common(p: argparse.ArgumentParser) -> None:
        p.add_argument("url", help="Start URL")
        p.add_argument("--provider", help="none | ollama | gemini | <litellm provider/model>")
        p.add_argument("--model", help="Model name (without provider prefix for ollama/gemini)")

    # crawl
    p_crawl = sub.add_parser("crawl", help="Crawl one page to Markdown (+ optional summary)")
    add_common(p_crawl)
    p_crawl.add_argument("--vision", action="store_true", help="Screenshot + multimodal analysis")
    p_crawl.add_argument("--output", type=Path, help="Also write Markdown to this file")

    # extract
    p_extract = sub.add_parser("extract", help="Structured extraction (CSS schema or LLM)")
    add_common(p_extract)
    p_extract.add_argument("--schema", help="Path to a Crawl4AI CSS schema JSON (no LLM)")
    p_extract.add_argument("--instruction", help="Natural-language extraction instruction (LLM)")

    # site-learn
    p_learn = sub.add_parser("site-learn", help="Inspect a site once and cache a SiteProfile")
    add_common(p_learn)
    p_learn.add_argument("--query", help="What you'll be looking for on this site")
    p_learn.add_argument("--max-pages", type=int, default=10)

    # media-harvest
    p_media = sub.add_parser("media-harvest", help="Find & download media matching a query")
    add_common(p_media)
    p_media.add_argument("--query", required=True, help="Context/keywords, e.g. 'blue dolphins'")
    p_media.add_argument("--kind", help="image | video | audio (default: the site adapter's)")
    p_media.add_argument("--site", help="Force a site adapter by name (default: auto by domain)")
    p_media.add_argument("--type", help="Site-specific media type facet, e.g. Lummi: photo|illustration|3d|all")
    p_media.add_argument("--match", help="keyword | vision | hybrid")
    p_media.add_argument("--limit", type=int, default=20)
    p_media.add_argument("--max-pages", type=int, default=20)
    p_media.add_argument("--max-depth", type=int, default=2)
    p_media.add_argument("--min-score", type=float, default=0.0)
    p_media.add_argument(
        "--scan", action="store_true",
        help="Full-page scroll to load lazy media (needed for SPAs like Pexels)",
    )
    p_media.add_argument("--wait-for", help="CSS/JS wait_for before scraping (e.g. 'css:video')")

    # news (query-driven; no URL)
    p_news = sub.add_parser("news", help="Fetch news headlines for a topic into a job folder")
    p_news.add_argument("--query", required=True, help="Topic, e.g. 'Nvidia earnings'")
    p_news.add_argument("--source", default="google", help="google | rss")
    p_news.add_argument("--feed", help="Feed URL (for --source rss)")
    p_news.add_argument("--country", default="US")
    p_news.add_argument("--region", help="Free-text region hint, e.g. 'California'")
    p_news.add_argument("--language", default="en")
    p_news.add_argument("--since-days", type=int, default=7)
    p_news.add_argument("--limit", type=int, default=20)

    # run (re-run a saved spec) + doctor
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
    return parser


def _spec_from_args(args: argparse.Namespace) -> dict:
    """Map argparse namespace → a partial spec dict (only user-set keys)."""
    # Query-driven tasks (news) have no URL positional.
    partial: dict = {"task": args.command, "url": getattr(args, "url", "") or ""}
    for key in ("provider", "model", "query", "match"):
        if getattr(args, key, None) is not None:
            partial[key] = getattr(args, key)
    if getattr(args, "kind", None):
        partial["media_kind"] = args.kind
    for key in ("limit", "max_pages", "max_depth", "min_score"):
        if getattr(args, key, None) is not None:
            partial[key] = getattr(args, key)
    options: dict = {}
    # News facets.
    for key in ("source", "feed", "country", "region", "language", "since_days"):
        if getattr(args, key, None) is not None:
            options[key] = getattr(args, key)
    if getattr(args, "site", None):
        options["site"] = args.site
    if getattr(args, "type", None):
        options["type"] = args.type
    if getattr(args, "vision", False):
        options["vision"] = True
    if getattr(args, "schema", None):
        options["schema"] = args.schema
    if getattr(args, "instruction", None):
        options["instruction"] = args.instruction
    if getattr(args, "output", None):
        options["output"] = str(args.output)
    if getattr(args, "scan", False):
        options["scan"] = True
    if getattr(args, "wait_for", None):
        options["wait_for"] = args.wait_for
    if options:
        partial["options"] = options
    return partial


async def _run_task(
    spec: TaskSpec, settings: Settings, task_id: str | None = None, *, json_output: bool = False,
) -> None:
    """Execute a task and print results. When ``json_output`` is True, emit a
    single JSON object to stdout so external consumers can parse it."""
    ctx = RunContext(spec, settings, task_id=task_id)
    if json_output:
        ctx.logger.echo = False  # suppress human-facing log lines
    ctx.save()  # write task.json + initial manifest up front
    task = TASKS.create(spec.task)
    try:
        result = await task.run(ctx)
    except Exception as error:  # noqa: BLE001 - surface cleanly, record in manifest
        ctx.logger.error(str(error))
        ctx.finish(status="error", error=str(error))
        if json_output:
            print(json.dumps({"status": "error", "error": str(error), "task_folder": str(ctx.dir)}))
        raise SystemExit(f"Error: {error}") from error
    ctx.finish(status="ok")

    if json_output:
        output = {
            "status": "ok",
            "summary": result.summary,
            "task_folder": str(ctx.dir),
            "manifest": str(ctx.path("manifest.json")),
            **result.data,
        }
        print(json.dumps(output, indent=2, default=str))
    else:
        print(f"\n\u2714 {result.summary}")
        print(f"  task folder: {ctx.dir}")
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


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    settings = Settings.load()
    json_out = getattr(args, "json_output", False)

    if args.command == "doctor":
        from .doctor import run_doctor

        raise SystemExit(run_doctor(settings))

    if args.command == "sites":
        from .sites import SITES

        if json_out:
            adapters = []
            for name in SITES.names():
                adapter = SITES.create(name)
                adapters.append({
                    "name": name,
                    "domains": list(adapter.domains),
                    "default_kind": adapter.default_kind or "auto",
                    "note": adapter.note or None,
                })
            adapters.append({"name": "generic", "domains": ["any"], "default_kind": "auto", "note": None})
            print(json.dumps(adapters, indent=2))
        else:
            print("Available site adapters (force with --site <name>):\n")
            for name in SITES.names():
                adapter = SITES.create(name)
                domains = ", ".join(adapter.domains) or "\u2014"
                print(f"  {name:10} [{domains}]  kind={adapter.default_kind or 'auto'}")
                if adapter.note:
                    print(f"             {adapter.note}")
            print("\n  generic     [any]  JSON profile from profiles/<domain>.json, else crawl-from-URL")
        return

    if args.command == "login":
        from .login import run_login

        raise SystemExit(run_login(
            args.site, settings, url=args.url,
            auto=args.auto, headless=args.headless, wait=args.wait,
        ))

    if args.command == "run":
        spec = TaskSpec.model_validate_json(args.spec.read_text(encoding="utf-8"))
        asyncio.run(_run_task(spec, settings, task_id=args.spec.parent.name, json_output=json_out))
        return

    partial = _spec_from_args(args)
    spec = resolve_spec(partial, settings)
    asyncio.run(_run_task(spec, settings, json_output=json_out))
