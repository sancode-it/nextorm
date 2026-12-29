"""Auto-generated ids are read back after an insert, on every database.

The PostgreSQL and MariaDB variants use the same environment variables as
``test_postgres.py`` and ``test_mariadb.py`` and are skipped when the server
is not reachable.
"""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import pytest

from nextorm import (
    PK,
    AsyncDatabase,
    Database,
    Entity,
    Opt,
    Req,
    Set,
    Single,
    async_capture_sql,
    capture_sql,
    db_session,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Generator


class GidParent(Entity):
    id: PK[int]
    name: Req[str] = Req()
    children: Set[GidChild] = Set(reverse="parent")


class GidChild(Entity):
    id: PK[int]
    parent: Single[GidParent] = Single(reverse="children")


class GidBare(Entity):
    """Nothing but the key."""

    id: PK[int]


class GidColumn(Entity):
    """The key column has its own name, which is a reserved word."""

    number: PK[int] = PK(column="order")
    note: Opt[str] = Opt()


class GidReserved(Entity):
    """Nothing but the key, in a table named by a reserved word."""

    _table_ = "order"
    id: PK[int]


ENTITIES: list[type[Entity]] = [GidParent, GidChild, GidBare, GidColumn, GidReserved]


def _connect_kwargs(provider: str) -> dict[str, Any]:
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


@pytest.fixture(params=["sqlite", "postgres", "mariadb"])
def provider(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def db(provider: str) -> Generator[Database, None, None]:
    database = Database(entities=ENTITIES)
    try:
        database.bind(provider, **_connect_kwargs(provider))
        database.generate_mapping()
        database.drop_all_tables(with_all_data=True)
    except Exception as exc:  # pragma: no cover
        database.close()
        pytest.skip(f"No {provider} server reachable: {exc}")
    database.create_tables()
    yield database
    database.drop_all_tables(with_all_data=True)
    database.close()


@pytest.fixture
async def adb(provider: str, db: Database) -> AsyncGenerator[AsyncDatabase, None]:
    if provider == "mariadb" and sys.implementation.name == "pypy":
        pytest.skip("asyncmy-backed MariaDB integration requires CPython")
    database = AsyncDatabase(entities=ENTITIES)
    await database.bind(provider, **_connect_kwargs(provider))
    # Each connection to ":memory:" is a new database, so create the tables here too
    await database.generate_mapping(create_tables=True)
    # Entity lookup takes the first matching database; make that the async one
    db.close()
    yield database
    await database.close()


def _parents_and_children(db: Database) -> tuple[list[Any], list[Any]]:
    parents = db.select_raw("SELECT id, name FROM gidparent ORDER BY id")
    children = db.select_raw("SELECT parent_id FROM gidchild")
    return [(r["id"], r["name"]) for r in parents], [r["parent_id"] for r in children]


class TestSync:
    def test_flush_sets_id_and_links_child(self, db: Database) -> None:
        with db_session:
            parent = GidParent(name="a")
            db.flush()
            assert parent.id == 1
            child = GidChild(parent=parent)
        assert child.id == 1
        assert _parents_and_children(db) == ([(1, "a")], [1])

    def test_unflushed_parent_is_inserted_once(self, db: Database) -> None:
        with db_session:
            GidChild(parent=GidParent(name="a"))
        assert _parents_and_children(db) == ([(1, "a")], [1])

    def test_change_after_flush_updates_the_same_row(self, db: Database) -> None:
        with db_session:
            parent = GidParent(name="a")
            db.flush()
            parent.name = "b"
        assert _parents_and_children(db) == ([(1, "b")], [])

    def test_save_and_insert_outside_session(self, db: Database) -> None:
        first = GidParent(name="a")
        db.save(first)
        second = GidParent(name="b")
        db.insert(second)
        assert (first.id, second.id) == (1, 2)

    def test_explicit_id_is_kept(self, db: Database) -> None:
        parent = GidParent(name="a", id=7)
        db.save(parent)
        assert parent.id == 7

    def test_key_only_entity_and_custom_key_column(self, db: Database) -> None:
        bare, column = GidBare(), GidColumn()
        db.save(bare)
        db.save(column)
        assert (bare.id, column.number) == (1, 1)

    # The query builder does not yet quote reserved words the MariaDB way
    @pytest.mark.parametrize("provider", ["sqlite", "postgres"])
    def test_key_only_entity_with_reserved_table_name(self, db: Database) -> None:
        row = GidReserved()
        db.save(row)
        assert row.id == 1

    def test_only_postgres_asks_for_returning(self, db: Database, provider: str) -> None:
        with capture_sql() as queries:
            db.save(GidParent(name="a"))
        assert queries[0].sql.endswith(" RETURNING id") is (provider == "postgres")


class TestAsync:
    async def test_ids_are_set_and_linked(self, adb: AsyncDatabase) -> None:
        async with db_session:
            parent = GidParent(name="a")
            await adb.aflush()
            assert parent.id == 1
            child = GidChild(parent=parent)
        assert child.id == 1
        children = await adb.aselect(GidChild).fetch_all()
        assert [c.id for c in children] == [1]

    async def test_key_only_entity_and_custom_key_column(self, adb: AsyncDatabase) -> None:
        bare, column = GidBare(), GidColumn()
        await adb.asave(bare)
        await adb.asave(column)
        assert (bare.id, column.number) == (1, 1)

    async def test_explicit_id_is_kept(self, adb: AsyncDatabase) -> None:
        parent = GidParent(name="a", id=7)
        await adb.asave(parent)
        assert parent.id == 7

    async def test_only_postgres_asks_for_returning(self, adb: AsyncDatabase, provider: str) -> None:
        async with async_capture_sql() as queries:
            await adb.asave(GidParent(name="a"))
        assert queries[0].sql.endswith(" RETURNING id") is (provider == "postgres")
