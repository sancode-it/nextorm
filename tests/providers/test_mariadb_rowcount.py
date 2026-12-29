"""MariaDB counts matched rows, so that unchanged values are not a conflict.

Skipped when no server is reachable.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pymysql
import pytest
from pymysql.constants import CLIENT

from nextorm import (
    PK,
    AsyncDatabase,
    Database,
    Entity,
    OptimisticCheckError,
    Req,
    db_session,
)
from nextorm.providers.mariadb import _with_found_rows
from tests.providers.servers import connect_kwargs, mapped_database

if TYPE_CHECKING:
    from collections.abc import Generator


class FoundRow(Entity):
    id: PK[int]
    name: Req[str] = Req(20)


@pytest.fixture
def db() -> Generator[Database, None, None]:
    yield from mapped_database("mariadb", [FoundRow])


def test_flag_is_added_to_the_callers_flags() -> None:
    assert _with_found_rows({})["client_flag"] == CLIENT.FOUND_ROWS
    combined = _with_found_rows({"client_flag": CLIENT.MULTI_STATEMENTS, "host": "h"})
    assert combined == {"client_flag": CLIENT.FOUND_ROWS | CLIENT.MULTI_STATEMENTS, "host": "h"}


def test_assigning_the_stored_value_is_not_a_conflict(db: Database) -> None:
    db.save(FoundRow(name="a"))
    with db_session:
        row = db.select(FoundRow).fetch_one()
        assert row is not None
        assert row.name == "a"
        row.name = "a"
    # Like SQLite and PostgreSQL, count matched rows, changed or not
    assert db.execute("UPDATE foundrow SET name = 'a'") == 1


def test_a_concurrent_change_is_still_detected(db: Database) -> None:
    db.save(FoundRow(name="a"))
    # Not a Database: its statements would join our db_session
    other = pymysql.connect(autocommit=True, **connect_kwargs("mariadb"))
    with pytest.raises(OptimisticCheckError), db_session:
        row = db.select(FoundRow).fetch_one()
        assert row is not None
        assert row.name == "a"  # only values that were read are checked
        row.name = "mine"
        # REPEATABLE READ keeps our snapshot, but the update sees the new value
        other.cursor().execute("UPDATE foundrow SET name = 'theirs'")
    other.close()


async def test_async_assigning_the_stored_value(db: Database) -> None:
    if sys.implementation.name == "pypy":
        pytest.skip("asyncmy-backed MariaDB integration requires CPython")
    adb = AsyncDatabase(entities=[FoundRow])
    await adb.bind("mariadb", **connect_kwargs("mariadb"))
    await adb.generate_mapping()
    db.save(FoundRow(name="a"))
    db.close()  # entity lookup takes the first matching database
    async with db_session:
        (row,) = await adb.aselect(FoundRow).fetch_all()
        assert row.name == "a"
        row.name = "a"
    await adb.close()
