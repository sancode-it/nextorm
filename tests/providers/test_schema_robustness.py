"""Keys, indexes, sequences and failed statements on live databases.

The PostgreSQL and MariaDB variants are skipped when the server is not reachable.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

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
    composite_index,
    composite_key,
    db_session,
)
from tests.providers.servers import connect_kwargs, mapped_database

if TYPE_CHECKING:
    from collections.abc import Generator


class RobIndexed(Entity):
    id: PK[int]
    name: Req[str] = Req()
    number: Req[int] = Req(index=True)
    note: Opt[str] = Opt()
    _unique_ = composite_key("name", "number")
    _index_ = composite_index("note", "number")


class RobCode(Entity):
    """A string key without a maximum length."""

    code: PK[str]
    uses: Set[RobUse] = Set(reverse="code")


class RobUse(Entity):
    id: PK[int]
    code: Single[RobCode] = Single(reverse="uses")


ENTITIES: list[type[Entity]] = [RobIndexed, RobCode, RobUse]


@pytest.fixture(params=["sqlite", "postgres", "mariadb"])
def provider(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def db(provider: str) -> Generator[Database, None, None]:
    yield from mapped_database(provider, ENTITIES)


def test_composite_key_and_indexes_are_created(db: Database) -> None:
    db.create_tables()  # repeatable
    db.save(RobIndexed(name="a", number=1))
    with pytest.raises(Exception, match=r"(?i)unique|duplicate"):
        db.save(RobIndexed(name="a", number=1))
    # The failed statement leaves the connection usable
    assert db.select(RobIndexed).count() == 1


def test_string_primary_key(db: Database) -> None:
    code = RobCode(code="x")
    db.save(code)
    db.save(RobUse(code=code))
    assert db.select(RobUse).count() == 1


def test_automatic_ids_continue_after_explicit_ones(db: Database) -> None:
    db.save(RobIndexed(id=5, name="a", number=1))
    db.save(RobIndexed(id=2, name="b", number=1))  # never moves the counter back
    row = RobIndexed(name="c", number=1)
    db.save(row)
    assert row.id == 6


@pytest.mark.parametrize("provider", ["postgres"])
def test_failed_ddl_is_rolled_back(db: Database) -> None:
    with pytest.raises(Exception, match="syntax"):
        db._sync_provider_instance.execute_ddl(db._ensure_connection(), ["CREATE nonsense"])  # type: ignore[union-attr]
    assert db.select(RobIndexed).count() == 0


async def test_async_failed_statements_and_explicit_ids(db: Database, provider: str) -> None:
    if provider == "mariadb" and sys.implementation.name == "pypy":
        pytest.skip("asyncmy-backed MariaDB integration requires CPython")
    adb = AsyncDatabase(entities=ENTITIES)
    await adb.bind(provider, **connect_kwargs(provider))
    await adb.generate_mapping(create_tables=True)
    db.close()  # entity lookup takes the first matching database
    await adb.asave(RobIndexed(id=5, name="a", number=1))
    with pytest.raises(Exception, match=r"(?i)unique|duplicate"):
        await adb.asave(RobIndexed(name="a", number=1))
    with pytest.raises(Exception, match="(?i)nonsense|syntax"):
        await adb._execute("SELECT nonsense FROM robindexed", [])
    with pytest.raises(Exception, match="(?i)nonsense|syntax"):
        await adb._execute_described("SELECT nonsense FROM robindexed", [])
    with pytest.raises(Exception, match="(?i)nonsense|syntax"):
        await adb._execute_dml("UPDATE robindexed SET nonsense = 1", [])
    with pytest.raises(Exception, match="(?i)nonsense|syntax"):
        async with db_session:  # here ending the session rolls back
            await adb._execute("SELECT nonsense FROM robindexed", [])
    row = RobIndexed(name="b", number=1)
    await adb.asave(row)
    assert row.id > 5
    await adb.asave(RobCode(code="x"))  # a key that no sequence generates
    if provider == "postgres":
        with pytest.raises(Exception, match="syntax"):
            await adb._async_provider_instance.execute_ddl(  # type: ignore[union-attr]
                adb._ensure_connection(), ["CREATE nonsense"]
            )
        assert await adb.aselect(RobIndexed).count() == 2
    await adb.close()


def _count(provider: str) -> int:
    """Count the committed ``robindexed`` rows from a separate connection."""
    other = Database(entities=ENTITIES)
    other.bind(provider, **connect_kwargs(provider))
    rows = other.select_raw("SELECT COUNT(*) AS n FROM robindexed")
    other.close()
    return int(rows[0]["n"])


_INSERT = "INSERT INTO robindexed (name, number, note) VALUES ('raw', 1, '')"


@pytest.mark.parametrize("provider", ["postgres", "mariadb"])
class TestTransactions:
    def test_raw_sql_in_session_is_committed(self, db: Database, provider: str) -> None:
        with db_session:
            db.execute(_INSERT)
            assert _count(provider) == 0
        assert _count(provider) == 1

    def test_raw_sql_in_failing_session_is_rolled_back(self, db: Database, provider: str) -> None:
        with pytest.raises(RuntimeError), db_session:
            db.execute(_INSERT)
            raise RuntimeError
        assert _count(provider) == 0

    def test_reads_outside_a_session_see_new_rows(self, db: Database, provider: str) -> None:
        assert db.select(RobIndexed).count() == 0
        other = Database(entities=ENTITIES)
        other.bind(provider, **connect_kwargs(provider))
        other.execute(_INSERT)
        other.close()
        assert db.select(RobIndexed).count() == 1

    async def test_async_raw_sql_in_session_is_committed(self, db: Database, provider: str) -> None:
        if provider == "mariadb" and sys.implementation.name == "pypy":
            pytest.skip("asyncmy-backed MariaDB integration requires CPython")
        adb = AsyncDatabase(entities=ENTITIES)
        await adb.bind(provider, **connect_kwargs(provider))
        await adb.generate_mapping()
        async with db_session:
            await adb._execute_dml(_INSERT, [])
        assert _count(provider) == 1
        await adb.close()


def test_migrate_keeps_the_migration_history() -> None:
    db = Database(entities=ENTITIES)
    db.bind("sqlite", ":memory:")
    db.generate_mapping(create_tables=True)
    db.execute("CREATE TABLE _nextorm_migrations (version TEXT PRIMARY KEY)")
    assert db.migrate() == []
    db.close()
