"""LLM providers — one class per backend, chosen by a registry.

Importing this package registers every provider (side effect of importing the
modules), so ``PROVIDERS`` is fully populated by the time anyone calls
``resolve``.
"""

from __future__ import annotations

from .base import LLMProvider
from .registry import PROVIDERS, resolve

# Import for the registration side effects.
from . import ollama as _ollama  # noqa: F401
from . import litellm as _litellm  # noqa: F401

__all__ = ["LLMProvider", "PROVIDERS", "resolve"]
