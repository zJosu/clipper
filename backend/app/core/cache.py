"""File-based artifact cache keyed by media identity (see ARCHITECTURE §3).

Artifacts are Pydantic models persisted as JSON together with a ``params`` fingerprint. A cached artifact is
returned only when its params match, so changing a model or a threshold transparently recomputes it.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.core.paths import atomic_write_text, cache_dir

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


def fingerprint(params: dict[str, Any]) -> str:
    raw = json.dumps(params, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


class ArtifactCache:
    def __init__(self, media_key: str) -> None:
        self.media_key = media_key
        self.root = cache_dir(media_key)

    def path(self, name: str) -> Path:
        return self.root / name

    def _file(self, name: str, params: dict[str, Any]) -> Path:
        return self.root / f"{name}.{fingerprint(params)}.json"

    def load(self, name: str, model: type[T], params: dict[str, Any]) -> T | None:
        f = self._file(name, params)
        if not f.exists():
            return None
        try:
            envelope = json.loads(f.read_text(encoding="utf-8"))
            return model.model_validate(envelope["data"])
        except (ValidationError, KeyError, json.JSONDecodeError) as exc:
            log.warning("discarding invalid cache entry", extra={"ctx": {"file": str(f), "error": str(exc)}})
            f.unlink(missing_ok=True)
            return None

    def save(self, name: str, value: BaseModel, params: dict[str, Any]) -> Path:
        f = self._file(name, params)
        envelope = {"name": name, "params": params, "data": value.model_dump(mode="json")}
        atomic_write_text(f, json.dumps(envelope, ensure_ascii=False))
        return f

    def invalidate(self, name: str) -> None:
        for f in self.root.glob(f"{name}.*.json"):
            f.unlink(missing_ok=True)
