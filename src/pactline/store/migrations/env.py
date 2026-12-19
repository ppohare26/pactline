"""Alembic environment: the URL and, when given, the open connection come from `store.db`."""

from __future__ import annotations

from alembic import context
from sqlalchemy import Connection

from pactline.store.db import engine_for
from pactline.store.models import Base

config = context.config
target_metadata = Base.metadata


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=connection.dialect.name == "sqlite",
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


connection = config.attributes.get("connection")
if connection is not None:
    _run(connection)
else:  # `alembic revision --autogenerate` while developing
    with engine_for(config.attributes["url"]).begin() as con:
        _run(con)
