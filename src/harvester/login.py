"""`harvest login <site>` — capture a reusable session for a gated site.

Modes:
  * default (interactive, visible browser): open the login page, you log in
    yourself, press Enter, session saved. Robust — a human handles Cloudflare,
    SMS, captcha, 2FA, OAuth.
  * ``--auto``: additionally autofill email/password from the adapter's
    ``credential_env`` before handing over — you only finish whatever's left.
  * ``--headless --wait N``: fully unattended attempt (autofill + submit, then
    poll N seconds for success). Works only when no human challenge appears.

The session (cookies + localStorage) is saved to ``profiles/auth/<site>.json``
(gitignored). ``adapter.auth()`` discovers it automatically on the next harvest.
Passwords are read from the environment and never logged.
"""

from __future__ import annotations

import os
import sys
import time

from .config import Settings
from .sites import SITES


def _looks_authenticated(context, login_url: str) -> bool:
    """Heuristic: any page has navigated off the login URL, or an auth-ish cookie
    (token/session/sid/auth) is now set."""
    pages = context.pages
    if pages and all("login" not in p.url and "/dev" not in p.url for p in pages):
        if any(p.url and p.url not in (login_url, "about:blank") for p in pages):
            return True
    for c in context.cookies():
        if any(k in c.get("name", "").lower() for k in ("token", "session", "sid", "auth", "sess")):
            return True
    return False


def run_login(
    site: str,
    settings: Settings,
    *,
    url: str | None = None,
    auto: bool = False,
    headless: bool = False,
    wait: int = 0,
) -> int:
    try:
        adapter = SITES.create(site)
    except KeyError as error:
        print(f"Error: {error}")
        return 1

    login_url = url or adapter.login_url or (f"https://{adapter.domains[0]}/" if adapter.domains else None)
    if not login_url:
        print(f"Error: no login URL known for {site!r}; pass --url")
        return 1

    dest = adapter.storage_state_path(settings)
    dest.parent.mkdir(parents=True, exist_ok=True)

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Error: Playwright is required. Run: poetry run crawl4ai-setup")
        return 1

    print(f"\nLogin for '{site}' → {login_url}")
    with sync_playwright() as p:
        # Anti-automation flags + a real UA reduce Cloudflare/bot friction. They
        # help but do NOT defeat an interactive Cloudflare/Turnstile challenge —
        # that still needs a visible browser and a human, which is why gated
        # logins default to headed.
        browser = p.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 900},
        )
        page = context.new_page()
        try:
            page.goto(login_url, wait_until="domcontentloaded", timeout=60000)
        except Exception as error:  # noqa: BLE001 - navigation hiccups are non-fatal
            print(f"(navigation warning: {error})")

        if auto and adapter.credential_env:
            email = os.getenv(adapter.credential_env[0])
            password = os.getenv(adapter.credential_env[1])
            if not (email and password):
                print(f"  (skipping autofill: set {adapter.credential_env[0]} and "
                      f"{adapter.credential_env[1]} in .env)")
            else:
                try:
                    adapter.perform_login(page, email, password)  # never logs the values
                    print("  autofilled and submitted the login form")
                except Exception as error:  # noqa: BLE001 - fall back to manual
                    print(f"  autofill incomplete ({error}); finish in the browser window")

        if wait > 0:  # unattended: poll for a success signal
            print(f"  waiting up to {wait}s for login to complete…")
            ok = False
            for _ in range(wait):
                time.sleep(1)
                try:
                    if _looks_authenticated(context, login_url):
                        ok = True
                        break
                except Exception:  # noqa: BLE001
                    pass
            print("  detected authenticated session" if ok else
                  "  no clear success signal (saving whatever state exists)")
        elif sys.stdin.isatty():  # interactive: human confirms
            print("→ Log in in the browser window, then come back here.")
            input("Press Enter AFTER you have logged in… ")
        else:
            print("  (non-interactive with no --wait; saving current state immediately)")

        context.storage_state(path=str(dest))
        os.chmod(dest, 0o600)  # live session tokens: owner-only
        browser.close()

    print(f"\n✔ Session saved to {dest}")
    print(f"  Try: harvest media-harvest https://{adapter.domains[0]}/ --query '…' --limit 5")
    print("  (adapter picks it up automatically; delete the file to log out)")
    return 0
