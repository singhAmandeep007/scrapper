"""Kling adapter — generative video; public site shows showcase clips only.

The marketing site (``kling.ai``) exposes a handful of demo videos on
``v*-kling.klingai.com`` — harvestable, but NOT a searchable library. Real,
query-driven content lives in the app (``app.klingai.com``), which is auth-gated
(302 for anonymous visitors), so like Pixverse it needs a session:

    KLING_STORAGE_STATE=/path/to/storage_state.json   # or KLING_COOKIE="…"

Without a session, ``--query`` can't be honoured — you get the public showcase
clips in page order (use ``--match order``).
"""

from __future__ import annotations

import os

from ..config import Settings
from .base import SiteAdapter, SiteAuth
from .registry import SITES


@SITES.register("kling")
class KlingAdapter(SiteAdapter):
    name = "kling"
    domains = ("kling.ai", "www.kling.ai", "app.klingai.com", "klingai.com")
    default_kind = "video"
    needs_scan = True
    login_url = "https://kling.ai/dev"
    credential_env = ("KLING_EMAIL", "KLING_PASSWORD")
    note = "Public site = showcase videos only. Community feed API (kling.ai/api/mixFeeds) requires a per-request Kwai `__NS_hxfalcon` signature, so it can't be replayed like Pixverse — no keyword-searchable harvest without browser-driven capture."

    def perform_login(self, page, email: str, password: str) -> None:
        import re as _re

        # The dev portal opens login in a modal; try to trigger it, then autofill.
        for trigger in ("Sign In", "Log In", "Login", "Sign in"):
            try:
                page.get_by_role("button", name=trigger).first.click(timeout=4000)
                break
            except Exception:  # noqa: BLE001 - keep trying triggers
                continue
        for tab in ("Email", "Sign in with email", "Continue with email"):
            try:
                page.get_by_text(tab, exact=False).first.click(timeout=3000)
                break
            except Exception:  # noqa: BLE001
                continue
        page.get_by_placeholder(_re.compile("email", _re.I)).first.fill(email, timeout=15000)
        page.locator('input[type="password"]').first.fill(password, timeout=15000)
        for submit in ("Sign In", "Log In", "Login", "Continue"):
            try:
                page.get_by_role("button", name=submit).first.click(timeout=4000)
                break
            except Exception:  # noqa: BLE001
                continue

    def search_urls(
        self, query: str, *, url: str, pages: int = 1, options: dict | None = None
    ) -> list[str]:
        # No public search endpoint; crawl whatever URL was given (homepage shows
        # the showcase reel). An authed app URL can be passed directly instead.
        return [url]

    def auth(self, settings: Settings) -> SiteAuth:
        storage_state = os.getenv("KLING_STORAGE_STATE")
        if not storage_state:
            saved = self.storage_state_path(settings)
            storage_state = str(saved) if saved.exists() else None
        cookie = os.getenv("KLING_COOKIE")
        cookies = None
        if cookie:
            cookies = [
                {"name": n.strip(), "value": v.strip(), "domain": ".klingai.com", "path": "/"}
                for n, _, v in (p.partition("=") for p in cookie.split(";")) if n.strip()
            ]
        return SiteAuth(cookies=cookies, storage_state=storage_state)
