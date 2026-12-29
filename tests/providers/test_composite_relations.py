"""Every relation operation with composite, string and default keys.

Runs on SQLite, PostgreSQL and MariaDB; the servers are skipped when not
reachable.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

import pytest

from nextorm import (
    PK,
    AsyncDatabase,
    Database,
    Entity,
    PrimaryKey,
    Req,
    Set,
    Single,
    db_session,
    select,
)
from nextorm._relations import join_table
from nextorm.entity import RelationInfo
from nextorm.fields import RelationKind, RelationSpec
from nextorm.query import EntityProxy
from nextorm.schema.builder import build_schema
from nextorm.sql.builder import SQLiteBuilder
from nextorm.sql.nodes import BinOp, ColumnRef, Literal, Param, RowRef, Select, Star
from tests.providers.servers import connect_kwargs, mapped_database

if TYPE_CHECKING:
    from collections.abc import Generator


class CmpShop(Entity):
    code: PK[str]


class CmpOrder(Entity):
    """A key made of a relation and a number."""

    shop: Single[CmpShop] = Single()
    number: Req[int] = Req()
    items: Set[CmpItem] = Set(reverse="order")
    notes: Set[CmpNote] = Set(reverse="order")
    tags: Set[CmpTag] = Set(reverse="orders")
    _pk_ = PrimaryKey("shop", "number")


class CmpItem(Entity):
    """Required reference: deleted with its order."""

    id: PK[int]
    order: Single[CmpOrder] = Single(reverse="items")


class CmpNote(Entity):
    """Optional reference: survives its order."""

    id: PK[int]
    order: Single[CmpOrder] = Single(reverse="notes", nullable=True)


class CmpTag(Entity):
    name: PK[str]
    orders: Set[CmpOrder] = Set(reverse="tags")


class CmpPerson(Entity):
    """Related to itself, many to many."""

    id: PK[int]
    name: Req[str] = Req()
    follows: Set[CmpPerson] = Set(reverse="followers")
    followers: Set[CmpPerson] = Set(reverse="follows")


ENTITIES: list[type[Entity]] = [CmpShop, CmpOrder, CmpItem, CmpNote, CmpTag, CmpPerson]


@pytest.fixture(params=["sqlite", "postgres", "mariadb"])
def provider(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def db(provider: str, monkeypatch: pytest.MonkeyPatch) -> Generator[Database, None, None]:
    for database in mapped_database(provider, ENTITIES):
        # select() looks for a module-level database
        monkeypatch.setattr(sys.modules[__name__], "_current_db", database, raising=False)
        yield database


def _fill(db: Database) -> None:
    """Two shops with order number 1, to catch conditions using half a key."""
    with db_session:
        for code in ("a", "b"):
            shop = CmpShop(code=code)
            order = CmpOrder(shop=shop, number=1)
            db.flush()
            CmpItem(order=order)
            CmpNote(order=order)
        CmpTag(name="x")
        CmpTag(name="y")


def _order(db: Database, shop: str = "a") -> CmpOrder:
    for order in db.select(CmpOrder).fetch_all():
        if order.shop.code == shop:
            return order
    raise AssertionError(shop)  # pragma: no cover


def _count(db: Database, table: str) -> int:
    return int(db.select_raw(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"])


class TestOneToMany:
    def test_read(self, db: Database) -> None:
        _fill(db)
        with db_session:
            order = _order(db)
            assert [i.order.shop.code for i in order.items] == ["a"]
            assert order.items.count() == 1
            item = next(iter(order.items))
            assert item in order.items
            assert item not in _order(db, "b").items

    def test_prefetch(self, db: Database) -> None:
        _fill(db)
        orders = db.select(CmpOrder).prefetch("items", "notes", "shop").fetch_all()
        assert [len(list(o.items)) for o in orders] == [1, 1]
        items = db.select(CmpItem).prefetch("order").fetch_all()
        assert sorted(i.order.shop.code for i in items) == ["a", "b"]

    def test_filters(self, db: Database) -> None:
        _fill(db)
        order = _order(db)
        assert len(db.select(CmpItem).filter(order=order).fetch_all()) == 1
        assert len(db.select(CmpItem).filter(CmpItem.order == order).fetch_all()) == 1
        assert len(db.select(CmpItem).filter(CmpItem.order != order).fetch_all()) == 1
        assert len(db.select(CmpItem).where(lambda i: i.order == order).fetch_all()) == 1
        assert len(select(i for i in CmpItem if i.order == order).fetch_all()) == 1
        assert len(select(i for i in CmpItem if i.order != order).fetch_all()) == 1
        assert len(select(i for i in CmpItem if i.order.number == 1).fetch_all()) == 2
        ordered = db.select(CmpItem).order_by(lambda i: i.order.number).fetch_all()
        assert len(ordered) == 2

    def test_null(self, db: Database) -> None:
        _fill(db)
        with db_session:
            note = db.select(CmpNote).filter(order=_order(db)).fetch_all()[0]
            _order(db).notes.remove(note)
        assert len(db.select(CmpNote).filter(CmpNote.order.is_null()).fetch_all()) == 1
        assert len(db.select(CmpNote).filter(order=None).fetch_all()) == 1
        loaded = db.select(CmpNote).order_by(CmpNote.id).fetch_all()
        assert loaded[0].order is None

    def test_add_and_clear(self, db: Database) -> None:
        _fill(db)
        with db_session:
            other = db.select(CmpNote).filter(order=_order(db, "b")).fetch_all()[0]
            _order(db).notes.add(other)
        with db_session:
            assert _order(db).notes.count() == 2
            _order(db).notes.clear()
        assert _count(db, "cmpnote") == 2
        assert _order(db).notes.count() == 0

    def test_delete_cascades_or_sets_null(self, db: Database) -> None:
        _fill(db)
        with db_session:
            db.delete_instance(_order(db))
        assert _count(db, "cmpitem") == 1
        assert _count(db, "cmpnote") == 2
        assert len(db.select(CmpNote).filter(CmpNote.order.is_null()).fetch_all()) == 1

    def test_is_none_in_generators_and_lambdas(self, db: Database) -> None:
        _fill(db)
        with db_session:
            CmpNote(order=None)
        none = select(n for n in CmpNote if n.order is None).fetch_all()
        some = select(n for n in CmpNote if n.order is not None).fetch_all()
        assert (len(none), len(some)) == (1, 2)
        either = select(n for n in CmpNote if n.order is None or n.id is not None).fetch_all()
        both = select(n for n in CmpNote if n.order is not None and n.id is not None).fetch_all()
        neither = select(n for n in CmpNote if n.order is None if n.id is None).fetch_all()
        assert (len(either), len(both), len(neither)) == (3, 2, 0)
        assert len(db.select(CmpNote).where(lambda n: n.order is None).fetch_all()) == 1


class TestManyToMany:
    def test_operations(self, db: Database) -> None:
        _fill(db)
        with db_session:
            x, y = db.select(CmpTag).order_by(CmpTag.name).fetch_all()
            _order(db).tags.add(x, y)
            _order(db, "b").tags.add(x)
        with db_session:
            x, y = db.select(CmpTag).order_by(CmpTag.name).fetch_all()
            order = _order(db)
            assert sorted(t.name for t in order.tags) == ["x", "y"]
            assert y in order.tags
            assert y not in _order(db, "b").tags
            assert sorted(o.shop.code for o in x.orders) == ["a", "b"]
            found = select(o for o in CmpOrder if y in o.tags).fetch_all()
            assert [o.shop.code for o in found] == ["a"]
            order.tags.remove(y)
            assert [t.name for t in order.tags] == ["x"]
            order.tags.clear()
            assert list(order.tags) == []
        assert _count(db, "cmporder_cmptag") == 1

    def test_prefetch(self, db: Database) -> None:
        _fill(db)
        with db_session:
            x, y = db.select(CmpTag).order_by(CmpTag.name).fetch_all()
            _order(db).tags.add(x, y)
        orders = db.select(CmpOrder).prefetch("tags").fetch_all()
        assert sorted(len(list(o.tags)) for o in orders) == [0, 2]
        tags = db.select(CmpTag).prefetch("orders").fetch_all()
        assert [len(list(t.orders)) for t in tags] == [1, 1]

    def test_delete_removes_links(self, db: Database) -> None:
        _fill(db)
        with db_session:
            _order(db).tags.add(db.select(CmpTag).fetch_all()[0])
        with db_session:
            db.delete_instance(_order(db))
        assert _count(db, "cmporder_cmptag") == 0

    def test_related_to_itself(self, db: Database) -> None:
        with db_session:
            ann, bob = CmpPerson(name="ann"), CmpPerson(name="bob")
            db.flush()
            ann.follows.add(bob)
        people = db.select(CmpPerson).order_by(CmpPerson.id).prefetch("follows").fetch_all()
        ann, bob = people
        assert [p.name for p in ann.follows] == ["bob"]
        assert list(bob.follows) == []
        with db_session:
            assert [p.name for p in bob.followers] == ["ann"]
            assert list(ann.followers) == []


class TestStringExists:
    def test_field_of_related_entity(self, db: Database) -> None:
        _fill(db)
        found = select(o for o in CmpOrder if 1 in o.items.id).fetch_all()
        assert [o.shop.code for o in found] == ["a"]


async def test_async(db: Database, provider: str) -> None:
    if provider == "mariadb" and sys.implementation.name == "pypy":
        pytest.skip("asyncmy-backed MariaDB integration requires CPython")
    _fill(db)
    with db_session:
        _order(db).tags.add(db.select(CmpTag).filter(name="x").fetch_all()[0])
    if provider == "sqlite":
        return  # a second connection to ":memory:" is another database
    adb = AsyncDatabase(entities=ENTITIES)
    await adb.bind(provider, **connect_kwargs(provider))
    await adb.generate_mapping()
    db.close()  # entity lookup takes the first matching database
    orders = await adb.aselect(CmpOrder).prefetch("items", "tags", "shop").fetch_all()
    assert sorted(len(list(o.items)) for o in orders) == [1, 1]
    assert sorted(len(list(o.tags)) for o in orders) == [0, 1]
    items = await adb.aselect(CmpItem).filter(order=orders[0]).prefetch("order").fetch_all()
    assert len(items) == 1
    await adb.close()


def test_composite_comparisons_render() -> None:
    def render(node: Any) -> str:
        return SQLiteBuilder().render(Select(columns=(Star(),), from_table="t", where=node))[0]

    row = RowRef((ColumnRef("a"), ColumnRef("b")))
    assert render(BinOp(row, "=", row)).endswith("(a = a) AND (b = b)")
    assert "NOT" in render(BinOp(row, "NOT IN", Param(value=[(1, 2)])))
    assert render(BinOp(Literal(None), "IS NOT", row)).endswith("(a IS NOT NULL) OR (b IS NOT NULL)")
    with pytest.raises(TypeError, match="composite key"):
        render(row)


class CmpNamed(Entity):
    """Names its join columns, partly from each side."""

    a: Req[int] = Req()
    b: Req[int] = Req()
    others: Set[CmpOther] = Set(reverse="named", table="links", columns=["la", "lb"])
    _pk_ = PrimaryKey("a", "b")


class CmpOther(Entity):
    named: Set[CmpNamed] = Set(reverse="others", column="other")


def test_join_table_names_from_both_sides() -> None:
    mine = join_table(CmpNamed, CmpNamed._relations_["others"], CmpOther)
    theirs = join_table(CmpOther, CmpOther._relations_["named"], CmpNamed)
    assert (mine.name, mine.owner_columns, mine.target_columns) == ("links", ("la", "lb"), ("other",))
    assert theirs.name == "links"
    assert theirs.owner_columns == mine.target_columns
    assert theirs.target_columns == mine.owner_columns
    assert set(build_schema([CmpNamed, CmpOther])["links"].column_names()) == {"la", "lb", "other"}


class CmpUser(Entity):
    id: PK[int]
    profile: Single[CmpProfile] = Single(reverse="user")


class CmpProfile(Entity):
    id: PK[int]
    user: Single[CmpUser] = Single(reverse="profile")


def test_prefetch_leaves_the_keyless_side_of_a_one_to_one_to_access() -> None:
    db = Database(entities=[CmpUser, CmpProfile])
    db.bind("sqlite", ":memory:")
    db.generate_mapping(create_tables=True)
    with db_session:
        CmpProfile(user=CmpUser())
    owning = "user_id" in db._schema["cmpprofile"].column_names()
    keyless, relation = (CmpUser, "profile") if owning else (CmpProfile, "user")
    (found,) = db.select(keyless).prefetch(relation).fetch_all()
    assert getattr(found, relation) is not None
    db.close()


def test_prefetch_skips_an_unresolvable_relation() -> None:
    db = Database(entities=[CmpOrder, CmpShop, CmpItem, CmpNote, CmpTag])
    db.bind("sqlite", ":memory:")
    db.generate_mapping(create_tables=True)
    with db_session:
        CmpOrder(shop=CmpShop(code="a"), number=1)
    ri = RelationInfo("ghost", RelationSpec(kind=RelationKind.SET, target="Nowhere"))
    CmpOrder._relations_["ghost"] = ri
    try:
        assert len(db.select(CmpOrder).prefetch("ghost").fetch_all()) == 1
    finally:
        del CmpOrder._relations_["ghost"]
    db.close()


def test_relations_compare_through_the_lambda_proxy() -> None:
    order = EntityProxy("cmpitem", CmpItem).order
    condition = order != None  # noqa: E711 -- builds SQL
    sql = SQLiteBuilder().render(Select(columns=(Star(),), from_table="t", where=condition))[0]
    assert sql.count("IS NOT NULL") == 2
    single = BinOp(ColumnRef("a"), "<>", Param(value=None))
    sql = SQLiteBuilder().render(Select(columns=(Star(),), from_table="t", where=single))[0]
    assert sql.endswith("a IS NOT NULL")
