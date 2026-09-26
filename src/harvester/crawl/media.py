"""Media kinds — how to find and download one type of media from a crawled page.

Image, video, and audio differ only in *which* ``result.media`` bucket they read
and which file extensions they expect, so they share a ``_UrlMediaKind`` base:
pull candidates from a bucket, resolve each ``src`` to an absolute URL, and
download the bytes. Adding a new media type is a three-line subclass + one
``MEDIA_KINDS`` entry — the media-harvest pipeline never changes.

Downloads use ``urllib`` (no new deps), run in a thread so the async pipeline
isn't blocked, and stream to disk in chunks so a large video doesn't sit in RAM.
"""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Protocol, runtime_checkable
from urllib.parse import urljoin

from crawl4ai import CrawlResult

from .. import net
from ..models import MediaCandidate
from ..registry import Registry

# Crawl4AI's per-item ``desc`` can be the whole page's text (identical for every
# item on the page), which bloats sidecars and flattens keyword scores. Cap it:
# the per-item ``alt`` carries the discriminating signal.
_DESC_MAX = 400

_IMAGE_EXT = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
    "image/gif": ".gif", "image/svg+xml": ".svg",
}
_VIDEO_EXT = {
    "video/mp4": ".mp4", "video/webm": ".webm", "video/ogg": ".ogv",
    "video/quicktime": ".mov", "application/x-mpegurl": ".m3u8",
}
_AUDIO_EXT = {
    "audio/mpeg": ".mp3", "audio/wav": ".wav", "audio/ogg": ".ogg",
    "audio/webm": ".weba", "audio/aac": ".aac",
}


@runtime_checkable
class MediaKind(Protocol):
    name: str

    def candidates(self, result: CrawlResult) -> list[MediaCandidate]: ...

    async def download(
        self, candidate: MediaCandidate, dest_dir: Path, stem: str,
        *, limiter: "net.RateLimiter | None" = None, retries: int = 3, timeout: int = 180,
    ) -> tuple[Path, int, str | None]: ...


MEDIA_KINDS: Registry[MediaKind] = Registry("media kind")


class _UrlMediaKind:
    """Base for any media whose items are ``{src, alt, desc, score, ...}`` in a
    ``result.media`` bucket and are fetched from a URL.

    Subclasses set ``name``, ``bucket`` (the media dict key), and ``ext_table``.
    """

    name: str = ""
    bucket: str = ""
    ext_table: dict[str, str] = {}
    default_ext: str = ".bin"

    def candidates(self, result: CrawlResult) -> list[MediaCandidate]:
        items = (result.media or {}).get(self.bucket, []) if result.media else []
        out: list[MediaCandidate] = []
        for item in items:
            src = item.get("src") or item.get("url")
            if not src:
                continue
            # srcs are often protocol-relative (//host/…) or page-relative (/x);
            # resolve against the page URL so the downloader gets a fetchable URL.
            src = urljoin(result.url, src)
            out.append(
                MediaCandidate(
                    src=src,
                    kind=self.name,
                    alt=item.get("alt") or item.get("title") or "",
                    desc=(item.get("desc") or "")[:_DESC_MAX],
                    source_score=float(item.get("score") or 0.0),
                    width=_maybe_int(item.get("width")),
                    height=_maybe_int(item.get("height")),
                    page_url=result.url,
                    # Keep the poster/thumbnail for videos so a matcher can judge
                    # a still frame without downloading the whole clip.
                    extra={k: item[k] for k in ("poster", "type") if item.get(k)},
                )
            )
        return out

    async def download(
        self,
        candidate: MediaCandidate,
        dest_dir: Path,
        stem: str,
        *,
        limiter: "net.RateLimiter | None" = None,
        retries: int = 3,
        timeout: int = 180,
    ) -> tuple[Path, int, str | None]:
        # Stream to a temp name (with retries + rate limiting + partial cleanup),
        # then choose the extension from the URL suffix if it has one, else the
        # *actual* response content-type (many CDNs serve extension-less URLs like
        # /assets/<hash>?auto=format — trusting the URL would mislabel a PNG .jpg).
        tmp = dest_dir / f"{stem}.part"
        size, content_type = await net.download_stream(
            candidate.src, tmp, timeout=timeout, retries=retries, limiter=limiter
        )
        ext = self._extension(candidate.src, content_type)
        path = dest_dir / f"{stem}{ext}"
        tmp.replace(path)
        return path, size, content_type

    def _extension(self, url: str, content_type: str | None) -> str:
        suffix = Path(url.split("?")[0]).suffix.lower()
        if suffix and len(suffix) <= 5:
            return suffix
        if content_type:
            base = content_type.split(";")[0].strip()
            return self.ext_table.get(base) or mimetypes.guess_extension(base) or self.default_ext
        return self.default_ext


@MEDIA_KINDS.register("image")
class ImageKind(_UrlMediaKind):
    name = "image"
    bucket = "images"
    ext_table = _IMAGE_EXT
    default_ext = ".jpg"


@MEDIA_KINDS.register("video")
class VideoKind(_UrlMediaKind):
    name = "video"
    bucket = "videos"
    ext_table = _VIDEO_EXT
    default_ext = ".mp4"


@MEDIA_KINDS.register("audio")
class AudioKind(_UrlMediaKind):
    name = "audio"
    bucket = "audios"
    ext_table = _AUDIO_EXT
    default_ext = ".mp3"


def _maybe_int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
