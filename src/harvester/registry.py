"""A tiny generic registry — the one extension seam the whole project leans on.

Every pluggable thing (LLM providers, tasks, media kinds, matchers) lives in a
``Registry``. Adding a new one is *one class + one decorator line*, never an
edit to a dispatch ``if/elif``. This is the sibling engine's "a provider is one
class with one REGISTRY entry" invariant, generalised.

    TASKS = Registry[Task]("task")

    @TASKS.register("crawl")
    class CrawlTask: ...

    TASKS["crawl"]          # -> the class
    TASKS.create("crawl")   # -> an instance
"""

from __future__ import annotations

from typing import Callable, Generic, Iterator, TypeVar

T = TypeVar("T")


class Registry(Generic[T]):
    """Name -> class map with a ``register`` decorator and helpful errors."""

    def __init__(self, label: str) -> None:
        # ``label`` names the kind of thing stored, purely for error messages.
        self._label = label
        self._items: dict[str, type[T]] = {}

    def register(self, name: str) -> Callable[[type[T]], type[T]]:
        def decorator(cls: type[T]) -> type[T]:
            if name in self._items:
                raise ValueError(f"{self._label} {name!r} is already registered")
            self._items[name] = cls
            return cls

        return decorator

    def __getitem__(self, name: str) -> type[T]:
        try:
            return self._items[name]
        except KeyError:
            available = ", ".join(sorted(self._items)) or "(none)"
            raise KeyError(
                f"unknown {self._label} {name!r}; available: {available}"
            ) from None

    def create(self, name: str, *args: object, **kwargs: object) -> T:
        return self[name](*args, **kwargs)

    def __contains__(self, name: object) -> bool:
        return name in self._items

    def names(self) -> list[str]:
        return sorted(self._items)

    def __iter__(self) -> Iterator[str]:
        return iter(sorted(self._items))
