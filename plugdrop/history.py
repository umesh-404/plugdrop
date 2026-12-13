"""Remembers which photos were already copied to this PC, one small file per phone."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path


class History:
    def __init__(self, folder: Path | None, udid: str):
        name = hashlib.sha256(udid.encode()).hexdigest()[:16]
        self._path = folder / f"copied-{name}.json" if folder else None
        self.ids: set[str] = set()
        if self._path and self._path.exists():
            try:
                self.ids = set(json.loads(self._path.read_text("utf-8")))
            except (OSError, ValueError):  # unreadable: start again, nothing else depends on it
                pass

    def add(self, ids: set[str]) -> bool:
        if ids <= self.ids:
            return False
        self.ids |= ids
        if self._path:
            temporary = self._path.with_suffix(".tmp")
            temporary.write_text(json.dumps(sorted(self.ids)), "utf-8")
            os.replace(temporary, self._path)
        return True
