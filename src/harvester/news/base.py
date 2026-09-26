"""NewsSource contract, the NewsItem model, and a shared RSS/Atom parser.

Feeds come in two dialects (RSS ``<item>`` and Atom ``<entry>``); one tolerant
parser handles both so every source can reuse it. Parsing uses the stdlib
(``xml.etree``) — no new dependency — and fetching goes through ``net`` so news
requests inherit the same retries and timeouts as everything else.
"""

from __future__ import annotations

import hashlib
import html
import re
from typing import Protocol, runtime_checkable
from xml.etree import ElementTree

from pydantic import BaseModel

from .. import net


class NewsItem(BaseModel):
    """One story — the unit a human picks from at the first pipeline gate."""

    id: str
    title: str
    url: str
    source: str = ""
    published: str = ""
    summary: str = ""
    thumbnail: str | None = None
    query: str = ""


@runtime_checkable
class NewsSource(Protocol):
    name: str

    async def fetch(
        self,
        query: str,
        *,
        country: str = "US",
        language: str = "en",
        region: str | None = None,
        since_days: int = 7,
        limit: int = 20,
    ) -> list[NewsItem]: ...


def item_id(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]


def _strip_html(text: str) -> str:
    # Strip tags, then decode entities (&nbsp; &amp; …) so downstream captions
    # and narration are clean plain text.
    return html.unescape(re.sub(r"<[^>]+>", "", text or "")).replace("\xa0", " ").strip()


def _tag(element: ElementTree.Element) -> str:
    """Local tag name without the namespace (``{http://…}entry`` → ``entry``)."""
    return element.tag.rsplit("}", 1)[-1]


async def fetch_feed(url: str, *, timeout: int = 30, retries: int = 3) -> bytes:
    data, _ = await net.fetch_bytes(url, timeout=timeout, retries=retries)
    return data


def parse_feed(xml_bytes: bytes, *, query: str = "", limit: int = 50) -> list[NewsItem]:
    """Parse RSS or Atom bytes into NewsItems (best-effort, namespace-agnostic)."""
    try:
        root = ElementTree.fromstring(xml_bytes)
    except ElementTree.ParseError:
        return []

    items: list[NewsItem] = []
    for node in root.iter():
        if _tag(node) not in ("item", "entry"):
            continue
        fields: dict[str, str] = {}
        link = ""
        source = ""
        thumb = None
        for child in node:
            tag = _tag(child)
            if tag == "link":
                # RSS: text; Atom: href attribute.
                link = (child.text or child.get("href") or "").strip()
            elif tag == "title":
                fields["title"] = _strip_html(child.text or "")
            elif tag in ("pubDate", "published", "updated"):
                fields.setdefault("published", (child.text or "").strip())
            elif tag in ("description", "summary", "content"):
                fields.setdefault("summary", _strip_html(child.text or "")[:400])
            elif tag == "source":
                source = (child.text or "").strip()
            elif tag in ("thumbnail", "content") and child.get("url"):
                thumb = child.get("url")
        if not link or not fields.get("title"):
            continue
        title = fields["title"]
        # Google News titles are "Headline - Source". Split the source out when we
        # don't have one, and strip a redundant trailing "- Source" when we do.
        if not source and " - " in title:
            title, _, source = title.rpartition(" - ")
        elif source and title.endswith(f" - {source}"):
            title = title[: -(len(source) + 3)]
        items.append(
            NewsItem(
                id=item_id(link),
                title=title.strip(),
                url=link,
                source=source,
                published=fields.get("published", ""),
                summary=fields.get("summary", ""),
                thumbnail=thumb,
                query=query,
            )
        )
        if len(items) >= limit:
            break
    return items
