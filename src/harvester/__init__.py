"""harvester — a modular, multi-task web-harvesting framework built on Crawl4AI.

The design mirrors the sibling ``anime-breakdown`` engine (see the parent
``self-hosted/CLAUDE.md``): a task is a directory, a provider/task/media-kind is
one class plus one registry entry, and config resolves ``defaults < profile <
task.json``. We orchestrate Crawl4AI's built-ins rather than reinventing them.
"""

from __future__ import annotations

__version__ = "0.2.0"
