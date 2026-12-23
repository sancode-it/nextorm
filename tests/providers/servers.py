"""Connections to the databases used by the cross-database tests.

Uses the same environment variables as ``test_postgres.py`` and
``test_mariadb.py``.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import pytest

from nextorm import Database

if TYPE_CHECKING:
    from collections.abc import Generator

    from nextorm import Entity


def connect_kwargs(provider: str) -> dict[str, Any]:
    """Return the ``bind()`` arguments for *provider*."""
    if provider == "sqlite":
        return {"filename": ":memory:"}
    if provider == "postgres":
        url = urlsplit(
            os.environ.get(
                "NEXTORM_POSTGRES_DSN", "postgresql://wadera:nextorm_test@localhost/nextorm_test"
            )
        )
        return {
            "host": url.hostname,
            "user": url.username,
            "password": url.password,
            "dbname": url.path.lstrip("/"),
        }
    return {
        "host": os.environ.get("NEXTORM_MARIADB_HOST", "127.0.0.1"),
        "user": os.environ.get("NEXTORM_MARIADB_USER", "nextorm"),
        "password": os.environ.get("NEXTORM_MARIADB_PASSWORD", "nextorm"),
        "database": os.environ.get("NEXTORM_MARIADB_DATABASE", "nextorm_test"),
    }


def mapped_database(provider: str, entities: list[type[Entity]]) -> Generator[Database, None, None]:
    """Yield a database with freshly created tables, dropping them afterwards."""
    database = Database(entities=entities)
    try:
        database.bind(provider, **connect_kwargs(provider))
        database.generate_mapping()
        database.drop_all_tables(with_all_data=True)
    except Exception as exc:  # pragma: no cover
        database.close()
        pytest.skip(f"No {provider} server reachable: {exc}")
    database.create_tables()
    yield database
    database.drop_all_tables(with_all_data=True)
    database.close()
