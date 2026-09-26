"""Site adapters — one selectable module per website's quirks.

Every site searches differently, hides its media in a different place, and has
its own tweaks (lazy loading, auth, genre taxonomies). A ``SiteAdapter`` captures
exactly that per-site knowledge behind a uniform interface, so the
``media-harvest`` pipeline stays generic and the caller only supplies a query.

Importing this package registers every adapter (side effect), so ``SITES`` is
populated and ``resolve()`` can pick one by domain.
"""

from __future__ import annotations

from .base import SiteAdapter
from .registry import SITES, resolve

# Import for the registration side effects.
from . import ncs as _ncs  # noqa: F401
from . import pixverse as _pixverse  # noqa: F401
from . import lummi as _lummi  # noqa: F401
from . import kling as _kling  # noqa: F401
from . import basedlabs as _basedlabs  # noqa: F401

__all__ = ["SiteAdapter", "SITES", "resolve"]
