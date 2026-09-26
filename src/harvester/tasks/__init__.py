"""Importing this package registers every task in the TASKS registry.

The CLI iterates ``TASKS`` to build subcommands, so a new task file plus its
``@TASKS.register`` line is all it takes to expose a new command.
"""

from __future__ import annotations

from .base import TASKS, Task, TaskResult

# Import for the registration side effects.
from . import crawl_page as _crawl_page  # noqa: F401
from . import extract as _extract  # noqa: F401
from . import site_learn as _site_learn  # noqa: F401
from . import media_harvest as _media_harvest  # noqa: F401
from . import news as _news  # noqa: F401

__all__ = ["TASKS", "Task", "TaskResult"]
