"""Storage layout helpers (see ARCHITECTURE §3). All paths derive from ``Settings.data_dir``."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.config import get_settings


def data_dir() -> Path:
    d = get_settings().data_dir
    d.mkdir(parents=True, exist_ok=True)
    return d


def _ensure(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p


def uploads_dir(upload_id: str) -> Path:
    return _ensure(data_dir() / "uploads" / upload_id)


def media_dir(project_id: str) -> Path:
    return _ensure(data_dir() / "media" / project_id)


def cache_dir(media_key: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", media_key)
    return _ensure(data_dir() / "cache" / safe)


def clip_dir(project_id: str, clip_id: str) -> Path:
    return _ensure(data_dir() / "projects" / project_id / "clips" / clip_id)


def exports_dir(project_id: str) -> Path:
    return _ensure(data_dir() / "exports" / project_id)


def tmp_root() -> Path:
    return _ensure(data_dir() / "tmp")


@contextmanager
def job_tmp_dir(job_id: str) -> Iterator[Path]:
    """Per-job scratch directory, always removed afterwards (also on cancellation / error)."""
    path = _ensure(tmp_root() / job_id)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def slugify(text: str, max_len: int = 60) -> str:
    s = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE).strip().lower()
    s = re.sub(r"[\s_-]+", "-", s)
    return (s[:max_len].strip("-")) or "clip"


def disk_free_bytes(path: Path | None = None) -> int:
    return shutil.disk_usage(path or data_dir()).free


def is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False
