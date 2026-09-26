"""Pixverse adapter — a gated generative-video app.

Quirk: ``app.pixverse.ai`` is behind login. Its explore/discover routes 404 for
anonymous visitors and the anonymous homepage exposes only placeholder assets, so
harvesting requires an authenticated browser session. This adapter reads that
session from the environment:

    PIXVERSE_STORAGE_STATE=/path/to/storage_state.json   # Playwright login state
    PIXVERSE_COOKIE="name=value; name2=value2"           # or a raw cookie header

Without one it still runs, but honestly reports that no media is reachable rather
than pretending. To capture a storage_state: log in once in a real browser and
export it (Playwright ``context.storage_state(path=...)``), or paste your session
cookie. Respect Pixverse's terms for any content you pull.
"""

from __future__ import annotations

import json
import re

import os

from ..config import Settings
from ..models import MediaCandidate
from .base import SiteAdapter, SiteAuth
from .registry import SITES

_FEED_API = "https://app-api.pixverse.ai/creative_platform/content/relation/list"
_STOPWORDS = {"and", "or", "the", "a", "of", "with", "in", "on"}


@SITES.register("pixverse")
class PixverseAdapter(SiteAdapter):
    name = "pixverse"
    domains = ("app.pixverse.ai", "pixverse.ai")
    default_kind = "video"
    needs_scan = True
    wait_for = None
    login_url = "https://app.pixverse.ai/login"
    credential_env = ("PIXVERSE_EMAIL", "PIXVERSE_PASSWORD")
    note = "Auth-gated. `harvest login pixverse --auto` once, then harvest pulls the community feed API and keyword-filters (feed is category-paginated, not text-searched)."

    def perform_login(self, page, email: str, password: str) -> None:
        # Form: <input placeholder="Email or Username"> + <input type=password>
        # + a plain "Login" button (distinct from "Login with Apple/Discord").
        page.get_by_placeholder("Email or Username").fill(email, timeout=20000)
        page.get_by_placeholder("Password").fill(password, timeout=20000)
        page.get_by_role("button", name="Login", exact=True).click(timeout=20000)

    async def harvest(self, ctx, spec) -> "list[MediaCandidate] | None":
        """Page the authed community-feed API and keyword-filter for the query.

        Pixverse's feed (``content/relation/list``) is category-paginated, not
        keyword-searchable, so we page it (offset/limit) and match each item's
        ``content``/``prompt`` against the query terms. Auth is the ``_ai_token``
        cookie sent as the ``token`` header; we call the API through a Playwright
        request context so the session cookies (and Cloudflare clearance) apply.
        """
        session = self.storage_state_path(ctx.settings)
        token = self._session_cookie(session, "_ai_token")
        if not token:
            ctx.logger.warn("no Pixverse session; run `harvest login pixverse --auto`")
            return []

        # Singularise ("dogs"→"dog") and match the stem with an optional plural,
        # so "dogs" also finds "dog", "Cat's", "cats".
        terms = [t for t in re.findall(r"[a-z0-9]+", (spec.query or "").lower()) if t not in _STOPWORDS]
        stems = [t[:-1] if t.endswith("s") and len(t) > 3 else t for t in terms]
        term_re = re.compile(r"\b(" + "|".join(map(re.escape, stems)) + r")s?\b", re.I) if stems else None
        want = max(spec.limit * 3, spec.limit)  # over-collect so ranking has choices

        from playwright.async_api import async_playwright

        candidates: list[MediaCandidate] = []
        scanned = 0
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(storage_state=str(session))
            headers = {"token": token, "ai-version": "web", "content-type": "application/json"}
            for offset in range(0, spec.max_pages * 50, 50):
                url = (f"{_FEED_API}?offset={offset}&limit=50&primary_category=1"
                       f"&secondary_category=113&platform=web&current=1"
                       f"&web_offset={offset}&app_offset=0")
                resp = await context.request.get(url, headers=headers)
                if resp.status != 200:
                    ctx.logger.warn(f"feed API HTTP {resp.status} at offset {offset}")
                    break
                items = ((await resp.json()).get("Resp") or {}).get("data") or []
                if not items:
                    break
                scanned += len(items)
                for it in items:
                    src = it.get("url")
                    if not src:
                        continue
                    text = f"{it.get('content','')} {it.get('prompt','')}"
                    if term_re and not term_re.search(text):
                        continue
                    candidates.append(MediaCandidate(
                        src=src, kind="video",
                        alt=(it.get("content") or "")[:120],
                        desc=(it.get("prompt") or "")[:200],
                        source_score=float(it.get("like_count") or it.get("likes") or 0),
                        page_url="https://app.pixverse.ai/",
                        extra={"feed_id": it.get("feed_id"), "duration": it.get("video_duration"),
                               "model": it.get("model_name")},
                    ))
                if len(candidates) >= want:
                    break
            await browser.close()

        ctx.logger.info(f"pixverse feed: scanned {scanned} items → {len(candidates)} match {spec.query!r}")
        return candidates

    def _session_cookie(self, session_path, name: str) -> str | None:
        if not session_path.exists():
            return None
        data = json.loads(session_path.read_text(encoding="utf-8"))
        for c in data.get("cookies", []):
            if c.get("name") == name:
                return c.get("value")
        return None

    def auth(self, settings: Settings) -> SiteAuth:
        # Precedence: explicit env var > a session saved by `harvest login`.
        storage_state = os.getenv("PIXVERSE_STORAGE_STATE")
        if not storage_state:
            saved = self.storage_state_path(settings)
            storage_state = str(saved) if saved.exists() else None
        cookie_header = os.getenv("PIXVERSE_COOKIE")
        cookies = None
        if cookie_header:
            cookies = [
                {"name": n.strip(), "value": v.strip(), "domain": ".pixverse.ai", "path": "/"}
                for n, _, v in (pair.partition("=") for pair in cookie_header.split(";"))
                if n.strip()
            ]
        return SiteAuth(cookies=cookies, storage_state=storage_state)
