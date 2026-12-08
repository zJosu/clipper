"""SQLite engine and session helpers."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Session, SQLModel, create_engine

from app.config import get_settings

_engine: Engine | None = None


def _set_sqlite_pragmas(dbapi_conn: Any, _record: Any) -> None:
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=5000")
    cur.close()


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        settings = get_settings()
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        _engine = create_engine(
            f"sqlite:///{settings.db_path}",
            connect_args={"check_same_thread": False},
        )
        event.listen(_engine, "connect", _set_sqlite_pragmas)
    return _engine


def reset_engine(url: str | None = None) -> Engine:
    """Used by tests to point at a temporary database."""
    global _engine
    if _engine is not None:
        _engine.dispose()
    _engine = None
    if url:
        _engine = create_engine(url, connect_args={"check_same_thread": False})
        event.listen(_engine, "connect", _set_sqlite_pragmas)
    return get_engine()


def init_db() -> None:
    from app.models import tables  # noqa: F401  (register tables)

    engine = get_engine()
    SQLModel.metadata.create_all(engine)
    migrate_add_missing_columns(engine)


def migrate_add_missing_columns(engine: Engine) -> list[str]:
    """Additive schema migration: ``create_all`` never alters existing tables, so columns added to the models
    after a database was created are appended here with ``ALTER TABLE ADD COLUMN`` (nullable / server default).
    Returns the list of ``table.column`` added. Never drops or rewrites data."""
    from sqlalchemy import inspect, text

    added: list[str] = []
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in SQLModel.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            existing = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in existing:
                    continue
                coltype = col.type.compile(dialect=engine.dialect)
                default = ""
                if not col.nullable:
                    py_default = getattr(col.default, "arg", None)
                    if isinstance(py_default, bool):
                        default = f" NOT NULL DEFAULT {int(py_default)}"
                    elif isinstance(py_default, (int, float)):
                        default = f" NOT NULL DEFAULT {py_default}"
                    elif isinstance(py_default, str):
                        default = " NOT NULL DEFAULT '" + py_default.replace("'", "''") + "'"
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {coltype}{default}'))
                added.append(f"{table.name}.{col.name}")
    if added:
        import logging

        logging.getLogger(__name__).info("database migrated", extra={"ctx": {"added_columns": added}})
    return added


@contextmanager
def session_scope() -> Iterator[Session]:
    with Session(get_engine(), expire_on_commit=False) as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise


def get_session() -> Iterator[Session]:
    """FastAPI dependency."""
    with Session(get_engine(), expire_on_commit=False) as session:
        yield session
