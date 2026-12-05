"""Persistent processing ledger so the pipeline never republishes the same clip."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def clip_key(source_id: str, start: float, end: float) -> str:
    raw = f"{source_id}:{start:.2f}:{end:.2f}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:16]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class State:
    """A tiny JSON ledger with atomic writes."""

    def __init__(self, path: str):
        self.path = Path(path)
        self.data: dict[str, Any] = {
            "version": 1,
            "sources": {},
            "clips": {},
            "published": [],
        }
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                self.data.update(loaded)
        except (json.JSONDecodeError, OSError):
            # Corrupt ledger should not abort a run; keep a backup and start fresh.
            backup = self.path.with_suffix(self.path.suffix + ".corrupt")
            try:
                self.path.replace(backup)
            except OSError:
                pass

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, indent=2, ensure_ascii=False)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    # -- sources ---------------------------------------------------------
    def source(self, source_id: str) -> Optional[dict[str, Any]]:
        return self.data["sources"].get(source_id)

    def source_done(self, source_id: str) -> bool:
        info = self.source(source_id)
        return bool(info and info.get("status") in {"clipped", "published", "skipped"})

    def mark_source(self, source_id: str, **fields: Any) -> None:
        info = self.data["sources"].setdefault(source_id, {})
        info.update(fields)
        info["updated_at"] = _now()
        self.save()

    # -- clips -----------------------------------------------------------
    def clip_done(self, key: str) -> bool:
        info = self.data["clips"].get(key)
        return bool(info and info.get("status") in {"rendered", "published", "skipped"})

    def clip_published(self, key: str) -> bool:
        info = self.data["clips"].get(key)
        return bool(info and info.get("status") == "published")

    def mark_clip(self, key: str, **fields: Any) -> None:
        info = self.data["clips"].setdefault(key, {})
        info.update(fields)
        info["updated_at"] = _now()
        self.save()

    def record_publish(self, key: str, result: dict[str, Any]) -> None:
        self.data["published"].append({"clip": key, "at": _now(), **result})
        # Keep the ledger bounded for long-running automation.
        if len(self.data["published"]) > 5000:
            self.data["published"] = self.data["published"][-5000:]
        self.save()
