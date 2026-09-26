"""NCS (NoCopyrightSounds) adapter — audio, extracted from the site's own markup.

Quirk: NCS tracks are NOT in ``result.media["audios"]`` (the mp3s are wired into
a JS player, not ``<audio>`` tags). Instead every track is one
``<a class="player-play" …>`` carrying all its metadata as data-attributes:

    data-url   → the mp3 (on ncsmusic.s3…amazonaws.com)
    data-track → title      data-artistraw → artist
    data-genre → genre      data-cover     → artwork

So we override ``extract`` to parse those attributes, and ``accept`` to filter by
genre — ``--query electronic`` expands to the electronic family (House, Electro,
Trap, DnB, …); any other query matches the genre substring directly.
"""

from __future__ import annotations

import html as html_lib
import re

from ..models import MediaCandidate, TaskSpec
from .base import SiteAdapter
from .registry import SITES

# One regex per Play button; data-attributes appear in a stable order but we pull
# each by name so order changes don't break us.
_PLAYER_RE = re.compile(r'<a\b[^>]*class="[^"]*player-play[^"]*"[^>]*>', re.IGNORECASE)
_ATTR_RE = re.compile(r'data-([\w-]+)="([^"]*)"')

# Genre families for fuzzy queries. "electronic" is an umbrella, not an NCS genre.
_GENRE_FAMILIES = {
    "electronic": (
        "house", "electro", "dance", "trap", "dubstep", "drum", "bass", "trance",
        "edm", "future", "garage", "techno", "hardstyle", "electronic",
    ),
}


@SITES.register("ncs")
class NCSAdapter(SiteAdapter):
    name = "ncs"
    domains = ("ncs.io", "www.ncs.io")
    default_kind = "audio"
    needs_scan = True  # more tracks load on scroll
    note = "NoCopyrightSounds. Audio lives in <a.player-play data-*>, not result.media. --query filters by genre (electronic → House/Electro/Trap/…)."

    def search_urls(
        self, query: str, *, url: str, pages: int = 1, options: dict | None = None
    ) -> list[str]:
        # NCS filters genre client-side, so we always crawl the music listing and
        # filter in ``accept``. (A future refinement: hit /music-search-proxy.)
        return ["https://ncs.io/music"]

    def extract(self, result, kind: str) -> list[MediaCandidate] | None:
        html = result.html or ""
        out: list[MediaCandidate] = []
        seen: set[str] = set()
        for tag in _PLAYER_RE.findall(html):
            attrs = {k: html_lib.unescape(v) for k, v in _ATTR_RE.findall(tag)}
            src = attrs.get("url")
            if not src or src in seen:
                continue
            seen.add(src)
            # data-artist is an <a> tag; strip it to plain text.
            artist = attrs.get("artistraw") or re.sub(r"<[^>]+>", "", attrs.get("artist", ""))
            out.append(
                MediaCandidate(
                    src=src,
                    kind="audio",
                    alt=attrs.get("track", ""),
                    desc=artist,
                    page_url=result.url,
                    extra={
                        "genre": attrs.get("genre", ""),
                        "artist": artist,
                        "cover": attrs.get("cover", ""),
                        "track_id": attrs.get("tid", ""),
                    },
                )
            )
        return out

    def accept(self, candidate: MediaCandidate, spec: TaskSpec) -> bool:
        query = (spec.query or "").strip().lower()
        if not query:
            return True
        genre = candidate.extra.get("genre", "").lower()
        wanted = _GENRE_FAMILIES.get(query, (query,))
        return any(term in genre for term in wanted)
