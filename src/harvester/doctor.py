"""``harvest doctor`` — a fast pre-flight check, in the spirit of crawl4ai-doctor.

Reports what's wired up (registries, provider config, browser runtime) so a user
knows before running a real task whether their environment is ready. Returns a
process exit code: 0 = healthy, 1 = a hard problem was found.
"""

from __future__ import annotations

from .config import Settings
from .crawl.media import MEDIA_KINDS
from .crawl.scoring import MATCHERS
from .llm import PROVIDERS
from .tasks import TASKS

_OK = "✔"
_WARN = "!"
_BAD = "✗"


def run_doctor(settings: Settings) -> int:
    problems = 0
    print("harvester doctor\n")

    print("Registries")
    print(f"  {_OK} tasks:       {', '.join(TASKS.names())}")
    print(f"  {_OK} providers:   {', '.join(PROVIDERS.names())}")
    print(f"  {_OK} media kinds: {', '.join(MEDIA_KINDS.names())}")
    print(f"  {_OK} matchers:    {', '.join(MATCHERS.names())}")

    print("\nConfiguration")
    print(f"  provider default: {settings.provider} (model: {settings.model or 'auto'})")
    print(f"  match default:    {settings.match}")
    print(f"  runs dir:         {settings.runs_dir.resolve()}")
    print(f"  profiles dir:     {settings.profiles_dir.resolve()}")

    print("\nProviders")
    if settings.provider == "ollama":
        problems += _check_ollama(settings)
    elif settings.provider in ("gemini",) or "/" in settings.provider:
        token = settings.llm_api_token
        mark = _OK if token else _WARN
        print(f"  {mark} {settings.provider}: API token {'set' if token else 'MISSING'}")
    else:
        print(f"  {_OK} none — zero-API-key path (keyword matching, statistical crawl)")

    print("\nBrowser runtime")
    problems += _check_browser()

    print()
    if problems:
        print(f"{_BAD} {problems} problem(s) found.")
    else:
        print(f"{_OK} All good.")
    return 1 if problems else 0


def _check_ollama(settings: Settings) -> int:
    import json
    import urllib.error
    import urllib.request

    base = settings.ollama_base_url.rstrip("/")
    try:
        with urllib.request.urlopen(f"{base}/api/tags", timeout=5) as response:
            tags = json.loads(response.read())
        models = [m.get("name") for m in tags.get("models", [])]
        print(f"  {_OK} ollama reachable at {base} ({len(models)} model(s))")
        return 0
    except (OSError, urllib.error.URLError) as error:
        print(f"  {_WARN} ollama not reachable at {base}: {error}. Is `ollama serve` running?")
        return 0  # a warning, not fatal — user may switch providers


def _check_browser() -> int:
    # A filesystem check (not a driver launch) keeps doctor fast and side-effect
    # free — launching sync_playwright here would leave dangling async tasks.
    from pathlib import Path

    cache = Path.home() / "Library" / "Caches" / "ms-playwright"  # macOS
    if not cache.exists():
        cache = Path.home() / ".cache" / "ms-playwright"  # linux
    chromium = sorted(cache.glob("chromium-*")) if cache.exists() else []
    if chromium:
        print(f"  {_OK} Playwright Chromium installed ({chromium[-1].name})")
        return 0
    print(f"  {_WARN} No Playwright Chromium found under {cache}")
    print("      Run: poetry run crawl4ai-setup")
    return 0
