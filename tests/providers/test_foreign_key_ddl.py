"""Live PostgreSQL and MariaDB checks for dependency-ordered table DDL.

Uses the same environment variables as ``test_postgres.py`` and
``test_mariadb.py``; tests are skipped when the server is not reachable.
"""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import pytest

from nextorm import AsyncDatabase, Database, Entity, PrimaryKey, Req, Set, Single, db_session
from nextorm.migrations import makemigrations, migrate
from nextorm.schema.core import Table

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

# Keys are supplied by the caller to keep these tests about the DDL


class FklAlpha(Entity):
    a: Req[int] = Req()
    b: Req[int] = Req()
    children: Set[FklBeta] = Set(reverse="parent")
    _pk_ = PrimaryKey("a", "b")


class FklBeta(Entity):
    n: Req[int] = Req()
    _pk_ = PrimaryKey("n")
    parent: Single[FklAlpha] = Single(reverse="children")


class FklFirst(Entity):
    n: Req[int] = Req()
    _pk_ = PrimaryKey("n")
    second: Single[FklSecond] = Single(nullable=True, reverse="firsts")
    seconds: Set[FklSecond] = Set(reverse="first")


class FklSecond(Entity):
    n: Req[int] = Req()
    _pk_ = PrimaryKey("n")
    first: Single[FklFirst] = Single(nullable=True, reverse="seconds")
    firsts: Set[FklFirst] = Set(reverse="second")


# Referencing entities first; FklFirst and FklSecond reference each other
ENTITIES: list[type[Entity]] = [FklBeta, FklAlpha, FklFirst, FklSecond]
_TABLES = {"fklalpha", "fklbeta", "fklfirst", "fklsecond"}


def _postgres_kwargs() -> dict[str, Any]:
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


def _mariadb_kwargs() -> dict[str, Any]:
    return {
        "host": os.environ.get("NEXTORM_MARIADB_HOST", "127.0.0.1"),
        "user": os.environ.get("NEXTORM_MARIADB_USER", "nextorm"),
        "password": os.environ.get("NEXTORM_MARIADB_PASSWORD", "nextorm"),
        "database": os.environ.get("NEXTORM_MARIADB_DATABASE", "nextorm_test"),
    }


_KWARGS = {"postgres": _postgres_kwargs, "mariadb": _mariadb_kwargs}


def _connect(provider: str) -> Database:
    db = Database(entities=ENTITIES)
    try:
        db.bind(provider, **_KWARGS[provider]())
        db.generate_mapping()
        # Clean up leftovers of an interrupted run
        db.drop_all_tables(with_all_data=True)
        db._execute_dml("DROP TABLE IF EXISTS _nextorm_migrations", [])
    except Exception as exc:  # pragma: no cover
        db.close()
        pytest.skip(f"No {provider} server reachable: {exc}")
    return db


@pytest.fixture(params=["postgres", "mariadb"])
def provider(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def db(provider: str) -> Generator[Database, None, None]:
    database = _connect(provider)
    yield database
    database.drop_all_tables(with_all_data=True)
    database._execute_dml("DROP TABLE IF EXISTS _nextorm_migrations", [])
    database.close()


def _tables(provider: str) -> set[str]:
    """Return the test tables that a *separate* connection sees, i.e. committed ones."""
    other = Database(entities=ENTITIES)
    other.bind(provider, **_KWARGS[provider]())
    schema = "current_schema()" if provider == "postgres" else "database()"
    rows = other.select_raw(
        f"SELECT table_name AS name FROM information_schema.tables WHERE table_schema = {schema}"
    )
    other.close()
    return {row["name"] for row in rows} & _TABLES


def _use(db: Database) -> None:
    """Exercise the composite key and both directions of the cycle."""
    with db_session:
        alpha = FklAlpha(a=1, b=2)
        FklBeta(n=1, parent=alpha)
        first = FklFirst(n=1)
        db.flush()
        second = FklSecond(n=1, first=first)
        db.flush()
        first.second = second
    with db_session:
        assert db.select(FklBeta).count() == 1
        assert db.select(FklFirst).count() == 1
        assert db.select_raw("SELECT second_id FROM fklfirst") == [{"second_id": 1}]


def test_create_is_repeatable_and_drop_works(db: Database, provider: str) -> None:
    db.generate_mapping(create_tables=True)
    assert _tables(provider) == _TABLES
    db.create_tables()
    _use(db)
    db.drop_all_tables(with_all_data=True)
    assert _tables(provider) == set()
    db.create_tables()
    assert _tables(provider) == _TABLES


def test_migrate(db: Database, provider: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # migrate() drops unknown tables, so hide whatever else the shared database holds
    def empty_schema(conn: object) -> dict[str, Table]:
        return {}

    monkeypatch.setattr(db._sync_provider_instance, "introspect", empty_schema)
    assert db.migrate()
    assert _tables(provider) == _TABLES
    _use(db)


def test_migration_files(db: Database, provider: str, tmp_path: Path) -> None:
    path = makemigrations(db, directory=tmp_path)
    assert path is not None
    assert migrate(db, directory=tmp_path) == [path.name]
    assert _tables(provider) == _TABLES
    _use(db)


async def test_async_create_and_drop(db: Database, provider: str) -> None:
    if provider == "mariadb" and sys.implementation.name == "pypy":
        pytest.skip("asyncmy-backed MariaDB integration requires CPython")
    async_db = AsyncDatabase(entities=ENTITIES)
    await async_db.bind(provider, **_KWARGS[provider]())
    await async_db.generate_mapping(create_tables=True)
    assert _tables(provider) == _TABLES
    await async_db.create_tables()
    await async_db.drop_all_tables(with_all_data=True)
    assert _tables(provider) == set()
    await async_db.close()
