"""The SiteAdapter contract — override only the hooks a given site needs.

A subclass declares the domains it handles and overrides whichever hooks encode
that site's quirks. Everything has a sensible default, so a minimal adapter is a
few lines and the generic path still works when no hook is overridden:

    @SITES.register("example")
    class ExampleAdapter(SiteAdapter):
        domains = ("example.com",)
        default_kind = "video"
        needs_scan = True
        def search_urls(self, query, *, url, pages=1):
            return [f"https://example.com/search?q={quote(query)}&p={p}"
                    for p in range(1, pages + 1)]

Hooks, in the order the pipeline calls them:
  * ``search_urls`` — where to start crawling for a query (default: the given URL)
  * ``needs_scan`` / ``wait_for`` — lazy-load handling
  * ``extract`` — site-specific candidate extraction (default: None → generic MEDIA_KINDS)
  * ``accept`` — per-candidate filter (genre, resolution, …)
  * ``auth`` — cookies / storage_state for gated sites
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from crawl4ai import CrawlResult

    from ..config import Settings
    from ..models import MediaCandidate, TaskSpec


@dataclass
class SiteAuth:
    """How to authenticate to a gated site (all optional)."""

    cookies: list[dict] | None = None
    headers: dict[str, str] | None = None
    storage_state: str | None = None  # path to a Playwright storage_state JSON

    def any(self) -> bool:
        return bool(self.cookies or self.headers or self.storage_state)


class SiteAdapter:
    """Base adapter — the generic behaviour every site gets for free."""

    name: str = "generic"
    domains: tuple[str, ...] = ()
    # If set, used when the user doesn't pass --kind.
    default_kind: str | None = None
    # Lazy-load handling defaults.
    needs_scan: bool = False
    wait_for: str | None = None
    # Human note surfaced by `harvest sites`.
    note: str = ""
    # Login page for `harvest login <name>` (gated sites set this).
    login_url: str | None = None
    # (EMAIL_ENV, PASSWORD_ENV) for `harvest login <name> --auto` autofill.
    credential_env: tuple[str, str] | None = None

    def perform_login(self, page, email: str, password: str) -> None:
        """Best-effort autofill+submit of this site's login form (sync Playwright
        ``page``). Override on gated adapters. Human handles whatever's left
        (Cloudflare, SMS, captcha) in the same visible browser."""
        raise NotImplementedError(f"{self.name} has no automated login form")

    def storage_state_path(self, settings: "Settings") -> "Path":
        """Where `harvest login` saves this site's session, and where ``auth``
        looks for it. Under ``profiles/auth/`` (gitignored — holds live tokens)."""
        from pathlib import Path

        return Path(settings.profiles_dir) / "auth" / f"{self.name}.json"

    def search_urls(
        self, query: str, *, url: str, pages: int = 1, options: dict | None = None
    ) -> list[str]:
        """Start URLs for a query. Default: crawl from the URL the user gave.

        ``options`` is ``spec.options`` — adapters that support facets (Lummi's
        media type, pagination) read it; others ignore it."""
        return [url]

    async def harvest(self, ctx, spec) -> "list[MediaCandidate] | None":
        """Full custom candidate acquisition, bypassing the HTML crawl pipeline.

        Return ``None`` to use the normal crawl+extract path. Override for sites
        whose media lives behind an authenticated JSON API rather than crawlable
        HTML (Pixverse's community feed). The task still ranks and downloads the
        returned candidates as usual.
        """
        return None

    def extract(self, result: "CrawlResult", kind: str) -> "list[MediaCandidate] | None":
        """Site-specific candidate extraction.

        Return ``None`` to let the pipeline use the generic ``MEDIA_KINDS[kind]``
        (reads ``result.media``). Override when the media isn't in ``result.media``
        — e.g. audio wired into JS players rather than ``<audio>`` tags.
        """
        return None

    def accept(self, candidate: "MediaCandidate", spec: "TaskSpec") -> bool:
        """Keep this candidate? Override to filter by genre, resolution, etc."""
        return True

    def auth(self, settings: "Settings") -> SiteAuth:
        """Credentials for gated sites. Default: none."""
        return SiteAuth()
