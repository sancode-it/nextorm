"""Reserved and mixed-case names in every kind of statement."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import pytest

from nextorm import PK, AsyncDatabase, Database, Entity, Opt, Req, Set, Single, db_session
from nextorm.sql.builder import MariaDBBuilder, PostgresBuilder
from nextorm.sql.identifiers import quote_identifier
from nextorm.sql.nodes import ColumnRef, Select, Star
from tests.providers.servers import connect_kwargs, mapped_database

if TYPE_CHECKING:
    from collections.abc import Generator


class User(Entity):
    """``user``, ``order`` and ``group`` are reserved words."""

    id: PK[int]
    order: Req[int] = Req()
    group: Opt[str] = Opt()
    displayName: Opt[str] = Opt()
    posts: Set[Window] = Set(reverse="user")


class Window(Entity):
    id: PK[int]
    user: Single[User] = Single(reverse="posts")


ENTITIES: list[type[Entity]] = [User, Window]


@pytest.fixture(params=["sqlite", "postgres", "mariadb"])
def provider(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def db(provider: str) -> Generator[Database, None, None]:
    yield from mapped_database(provider, ENTITIES)


def test_quote_identifier() -> None:
    assert quote_identifier("name") == "name"
    assert quote_identifier("User") == '"User"'
    assert quote_identifier("user", "`") == "`user`"
    assert quote_identifier("*") == "*"


def test_dialect_builders() -> None:
    stmt = Select(columns=(Star("user"),), from_table="user", offset=1)
    assert PostgresBuilder().render(stmt)[0] == 'SELECT "user".* FROM "user" LIMIT ALL OFFSET 1'
    sql = MariaDBBuilder().render(Select(columns=(ColumnRef("order"),), from_table="t", offset=1))
    assert sql[0] == "SELECT `order` FROM t LIMIT 18446744073709551615 OFFSET 1"


def test_insert_read_update_delete(db: Database) -> None:
    with db_session:
        user = User(order=2, group="b", displayName="B")
        User(order=1, group="a", displayName="A")
        db.flush()
        Window(user=user)
    with db_session:
        found = db.select(User).filter(order=2).fetch_one()
        assert found is not None
        assert (found.group, found.displayName) == ("b", "B")
        found.group = "c"
    query = db.select(User).order_by(User.order)
    assert [u.order for u in query.fetch_all()] == [1, 2]
    assert [u.order for u in query.offset(1).fetch_all()] == [2]
    assert db.select(User).filter(User.group == "c").count() == 1
    assert db.select(User).group_concat("group", "+") in ("a+c", "c+a")
    assert db.select(User).filter(order=1).group_concat("group", "+") == "a"
    with pytest.raises(RuntimeError, match="not empty"):
        db.drop_all_tables()
    assert db.select(Window).delete() == 1
    assert db.select(User).delete() == 2


async def test_async(db: Database, provider: str) -> None:
    if provider == "mariadb" and sys.implementation.name == "pypy":
        pytest.skip("asyncmy-backed MariaDB integration requires CPython")
    adb = AsyncDatabase(entities=ENTITIES)
    await adb.bind(provider, **connect_kwargs(provider))
    await adb.generate_mapping(create_tables=True)
    db.close()  # entity lookup takes the first matching database
    await adb.asave(User(order=1, group="a"))
    await adb.asave(User(order=2, group="b"))
    found = await adb.aselect(User).filter(order=2).fetch_all()
    assert [u.group for u in found] == ["b"]
    assert await adb.aselect(User).group_concat("group", "+") in ("a+b", "b+a")
    with pytest.raises(RuntimeError, match="not empty"):
        await adb.drop_all_tables()
    await adb.close()
