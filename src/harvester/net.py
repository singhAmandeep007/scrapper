"""Shared network primitives — retries, per-host rate limiting, resilient fetch.

Every byte that enters a task folder comes through here, so robustness lives in
one place: transient failures retry with exponential backoff, downloads stream to
disk (large videos never sit in RAM) and clean up their partial file on failure,
and a ``RateLimiter`` keeps us polite to any single host even while downloads run
in parallel. urllib is used deliberately (no new dependency); blocking calls run
in a thread so the async pipeline keeps moving.
"""

from __future__ import annotations

import asyncio
import time
import urllib.request
from pathlib import Path
from typing import Awaitable, Callable, TypeVar
from urllib.parse import urlparse

T = TypeVar("T")

_UA = "harvester/0.2 (+https://github.com)"
# Transient network errors worth retrying; a 404 is not (it won't fix itself),
# but urllib raises HTTPError for those — callers that care can inspect. We retry
# broadly on OSError/URLError which covers timeouts, resets and DNS blips.
_RETRYABLE = (OSError,)


class RateLimiter:
    """Enforces a minimum interval between requests to the same host.

    Concurrency-safe: a per-host lock serialises the spacing check so N parallel
    downloads to one host still respect the delay, while downloads to *different*
    hosts run unthrottled.
    """

    def __init__(self, min_interval: float = 0.0) -> None:
        self.min_interval = min_interval
        self._last: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def wait(self, url: str) -> None:
        if self.min_interval <= 0:
            return
        host = urlparse(url).netloc
        lock = self._locks.setdefault(host, asyncio.Lock())
        async with lock:
            elapsed = time.monotonic() - self._last.get(host, 0.0)
            if elapsed < self.min_interval:
                await asyncio.sleep(self.min_interval - elapsed)
            self._last[host] = time.monotonic()


async def retry_async(
    fn: Callable[[], Awaitable[T]],
    *,
    retries: int = 3,
    backoff: float = 1.5,
    exceptions: tuple[type[BaseException], ...] = _RETRYABLE,
    on_retry: Callable[[int, BaseException], None] | None = None,
) -> T:
    """Call ``fn`` up to ``retries`` times, sleeping ``backoff**attempt`` between."""
    last: BaseException | None = None
    for attempt in range(1, max(retries, 1) + 1):
        try:
            return await fn()
        except exceptions as error:
            last = error
            if attempt >= retries:
                break
            if on_retry:
                on_retry(attempt, error)
            await asyncio.sleep(backoff ** attempt)
    assert last is not None
    raise last


async def download_stream(
    url: str,
    dest: Path,
    *,
    timeout: int = 180,
    retries: int = 3,
    backoff: float = 1.5,
    limiter: RateLimiter | None = None,
    on_retry: Callable[[int, BaseException], None] | None = None,
) -> tuple[int, str | None]:
    """Stream ``url`` to ``dest`` (chunked), with retries + rate limiting.

    Returns ``(bytes_written, content_type)``. On failure the partial file is
    removed so a retry (or the caller) never sees a truncated download.
    """

    async def once() -> tuple[int, str | None]:
        if limiter:
            await limiter.wait(url)
        return await asyncio.to_thread(_stream_to_disk, url, dest, timeout)

    return await retry_async(once, retries=retries, backoff=backoff, on_retry=on_retry)


async def fetch_bytes(
    url: str,
    *,
    timeout: int = 60,
    retries: int = 3,
    backoff: float = 1.5,
    limiter: RateLimiter | None = None,
) -> tuple[bytes, str | None]:
    """Fetch a full resource into memory (used by the vision matcher)."""

    async def once() -> tuple[bytes, str | None]:
        if limiter:
            await limiter.wait(url)
        return await asyncio.to_thread(_read_all, url, timeout)

    return await retry_async(once, retries=retries, backoff=backoff)


def _stream_to_disk(url: str, path: Path, timeout: int) -> tuple[int, str | None]:
    request = urllib.request.Request(url, headers={"User-Agent": _UA})
    total = 0
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response, path.open("wb") as fh:
            content_type = response.headers.get_content_type()
            while chunk := response.read(1 << 16):
                fh.write(chunk)
                total += len(chunk)
        return total, content_type
    except BaseException:
        path.unlink(missing_ok=True)  # never leave a truncated file behind
        raise


def _read_all(url: str, timeout: int) -> tuple[bytes, str | None]:
    request = urllib.request.Request(url, headers={"User-Agent": _UA})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(), response.headers.get_content_type()
