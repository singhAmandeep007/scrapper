"""RunLogger — a verbatim, copy-pasteable log of everything a task did.

The sibling engine logs "every shelled command verbatim to run.log". We can't
shell out (Crawl4AI is a library), so instead we log every crawl, LLM call, and
download with its key params. If a run looks wrong, ``run.log`` is the first
place to look, and it is written incrementally so a crash still leaves a trail.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path


class RunLogger:
    def __init__(self, path: Path, *, echo: bool = True) -> None:
        self.path = path
        self.echo = echo
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Truncate on open so a re-run starts clean.
        self._fh = self.path.open("w", encoding="utf-8")

    def _write(self, level: str, message: str) -> None:
        stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
        line = f"{stamp} {level:5} {message}"
        self._fh.write(line + "\n")
        self._fh.flush()
        if self.echo:
            stream = sys.stderr if level in ("WARN", "ERROR") else sys.stdout
            print(line, file=stream)

    def info(self, message: str) -> None:
        self._write("INFO", message)

    def warn(self, message: str) -> None:
        self._write("WARN", message)

    def error(self, message: str) -> None:
        self._write("ERROR", message)

    def step(self, message: str) -> None:
        # Visually separates pipeline stages in the log.
        self._write("STEP", f"── {message} ──")

    def close(self) -> None:
        if not self._fh.closed:
            self._fh.close()

    def __enter__(self) -> "RunLogger":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
