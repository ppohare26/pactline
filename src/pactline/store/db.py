"""Connections to the metadata store (ADR-0003).

PostgreSQL 16 is the store for local runs and CI; any SQLAlchemy URL in `PACTLINE_METADATA_URL`
overrides it (SQLite for unit tests and `make demo`). The same models and migrations serve both.

* The application connects as `pactline_app` (no DDL, no DELETE on history) once
  `PACTLINE_PG_APP_PASSWORD` is set; `pactline db upgrade` runs as the migrator (`PACTLINE_PG_USER`).
* A SQLite store is migrated on first use. A PostgreSQL store is migrated only by
  `pactline db upgrade`; the app refuses to write to a store that is behind.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum
from importlib import resources
from typing import Any

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import URL, Engine, create_engine, event, make_url
from sqlalchemy.orm import Session, sessionmaker

from pactline.config import Settings, get_settings


class StoreError(RuntimeError):
    """The metadata store is not configured, not reachable or not migrated."""


class Role(StrEnum):
    APP = "app"
    MIGRATOR = "migrator"
    READONLY = "readonly"


APP_ROLE = "pactline_app"
READONLY_ROLE = "pactline_readonly"


def metadata_url(settings: Settings, role: Role = Role.APP) -> URL:
    """The store's URL for `role`. It holds a password: never log it (use `describe`)."""
    if settings.metadata_url is not None:
        return make_url(settings.metadata_url.get_secret_value())
    user, password = settings.pg_user, settings.pg_password
    if role is Role.APP and settings.pg_app_password is not None:
        user, password = APP_ROLE, settings.pg_app_password
    elif role is Role.READONLY and settings.pg_readonly_password is not None:
        user, password = READONLY_ROLE, settings.pg_readonly_password
    if password is None:
        raise StoreError(
            "no metadata store configured: set PACTLINE_PG_PASSWORD (run `make env`) or PACTLINE_METADATA_URL"
        )
    return URL.create(
        "postgresql+psycopg",
        username=user,
        password=password.get_secret_value(),
        host=settings.pg_host,
        port=settings.pg_port,
        database=settings.pg_db,
    )


def describe(url: URL) -> str:
    """The URL without its password, safe for logs and `pactline doctor`."""
    return url.render_as_string(hide_password=True)


def is_sqlite(url: URL) -> bool:
    return url.get_backend_name() == "sqlite"


_engines: dict[str, Engine] = {}
_migrated: set[str] = set()
_lock = threading.Lock()


def _sqlite_pragmas(dbapi_con: Any, _record: Any) -> None:
    cur = dbapi_con.cursor()
    cur.execute("PRAGMA foreign_keys = ON")
    cur.execute("PRAGMA busy_timeout = 5000")  # the CLI and the API may write at the same time
    cur.close()


def engine_for(url: URL) -> Engine:
    key = url.render_as_string(hide_password=False)
    with _lock:
        engine = _engines.get(key)
        if engine is None:
            if is_sqlite(url):
                if url.database and url.database != ":memory:":
                    from pathlib import Path

                    Path(url.database).parent.mkdir(parents=True, exist_ok=True)
                engine = create_engine(url)
                event.listen(engine, "connect", _sqlite_pragmas)
            else:
                engine = create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)
            _engines[key] = engine
        return engine


def dispose_all() -> None:
    """Close every pooled connection (tests; switching stores)."""
    with _lock:
        for engine in _engines.values():
            engine.dispose()
        _engines.clear()
        _migrated.clear()


# ---------------------------------------------------------------- migrations
def alembic_config(url: URL) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(resources.files("pactline.store") / "migrations"))
    cfg.attributes["url"] = url
    return cfg


def head_revision() -> str:
    script = ScriptDirectory.from_config(alembic_config(make_url("sqlite://")))
    head = script.get_current_head()
    if head is None:  # pragma: no cover - the package ships its migrations
        raise StoreError("no migrations found in the package")
    return head


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as con:
        return MigrationContext.configure(con).get_current_revision()


def upgrade(url: URL) -> None:
    """Bring the store's schema to the newest revision (idempotent)."""
    cfg = alembic_config(url)
    engine = engine_for(url)
    with engine.begin() as con:
        cfg.attributes["connection"] = con
        command.upgrade(cfg, "head")
    _migrated.add(url.render_as_string(hide_password=False))


def ready_engine(settings: Settings | None = None, role: Role = Role.APP) -> Engine:
    """An engine on a store at the newest schema: SQLite is migrated here, PostgreSQL must
    already be (by `pactline db upgrade`, which can create the roles the app connects as)."""
    settings = settings or get_settings()
    url = metadata_url(settings, role)
    key = url.render_as_string(hide_password=False)
    engine = engine_for(url)
    if key in _migrated:
        return engine
    try:
        current = current_revision(engine)
    except Exception as exc:  # driver errors differ per database
        raise StoreError(f"metadata store {describe(url)} is not reachable: {exc}") from exc
    if current != head_revision():
        if not is_sqlite(url):
            raise StoreError(
                f"metadata store {describe(url)} is at revision {current or 'none'}, "
                f"expected {head_revision()}: run `pactline db upgrade`"
            )
        upgrade(url)
    _migrated.add(key)
    return engine


@contextmanager
def session(settings: Settings | None = None) -> Iterator[Session]:
    """A transaction on the store: committed when the block ends, rolled back on an error."""
    factory = sessionmaker(ready_engine(settings), expire_on_commit=False)
    with factory.begin() as s:
        yield s
