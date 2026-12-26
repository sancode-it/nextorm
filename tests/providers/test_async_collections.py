"""Relation collections of an ``AsyncDatabase``.

Runs on SQLite (in a file), PostgreSQL and MariaDB; the servers are skipped
when not reachable.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from nextorm import (
    AsyncDatabase,
    Database,
    Entity,
    PrimaryKey,
    Req,
    Set,
    Single,
    db_session,
)
from tests.providers.servers import connect_kwargs

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path


class AcShop(Entity):
    name: Req[str] = Req()


class AcOrder(Entity):
    """Composite key with a generated part."""

    shop: Single[AcShop] = Single()
    number: Req[int] = Req()
    items: Set[AcItem] = Set(reverse="order")
    notes: Set[AcNote] = Set(reverse="order")
    tags: Set[AcTag] = Set(reverse="orders")
    _pk_ = PrimaryKey("shop", "number")


class AcItem(Entity):
    """Required reference."""

    name: Req[str] = Req()
    order: Single[AcOrder] = Single(reverse="items")


class AcNote(Entity):
    """Optional reference."""

    order: Single[AcOrder] = Single(reverse="notes", nullable=True)


class AcTag(Entity):
    name: Req[str] = Req()
    orders: Set[AcOrder] = Set(reverse="tags")


ENTITIES: list[type[Entity]] = [AcShop, AcOrder, AcItem, AcNote, AcTag]


@pytest.fixture(params=["sqlite", "postgres", "mariadb"])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncGenerator[AsyncDatabase, None]:
    provider = str(request.param)
    kwargs = connect_kwargs(provider)
    if provider == "sqlite":
        kwargs = {"filename": str(tmp_path / "async.db")}
    database = AsyncDatabase(entities=ENTITIES)
    try:
        await database.bind(provider, **kwargs)
        await database.generate_mapping()
        await database.drop_all_tables(with_all_data=True)
    except Exception as exc:  # pragma: no cover
        await database.close()
        pytest.skip(f"No {provider} server reachable: {exc}")
    await database.create_tables()
    yield database
    await database.drop_all_tables(with_all_data=True)
    await database.close()


def _order(number: int = 1) -> AcOrder:
    return AcOrder(shop=AcShop(name="s"), number=number)


async def _count(db: AsyncDatabase, table: str) -> int:
    return int((await db.select_raw(f"SELECT COUNT(*) AS n FROM {table}"))[0]["n"])


async def _loaded(db: AsyncDatabase) -> AcOrder:
    (order,) = await db.aselect(AcOrder).filter(number=1).fetch_all()
    return order


async def test_add_new_objects_and_read(db: AsyncDatabase) -> None:
    async with db_session:
        order = _order()
        tag = AcTag(name="x")
        await order.tags.aadd(tag)
        await order.items.aadd([AcItem(name="a", order=order)])
        await order.notes.aadd(AcNote())
    assert [await _count(db, t) for t in ("acorder_actag", "acitem", "acnote")] == [1, 1, 1]

    order = await _loaded(db)
    (tag,) = await db.aselect(AcTag).fetch_all()
    for collection in (order.tags, order.items, order.notes):
        assert await collection.acount() == 1
        assert not await collection.ais_empty()
    assert await order.tags.acontains(tag)
    assert await tag.orders.acontains(order)
    assert not await order.tags.acontains("x")
    (item,) = await order.items.aload()
    assert await order.items.acontains(item)
    # Loaded collections also work as plain ones
    assert len(order.items) == 1
    assert [i.name for i in order.items] == ["a"]
    assert item in order.items
    assert await order.items.aload() == [item]


async def test_query_methods(db: AsyncDatabase) -> None:
    async with db_session:
        order = _order()
        await order.items.acreate(name="b")
        await order.items.acreate(name="a")
        await order.tags.acreate(name="x")
    order = await _loaded(db)
    ordered: Any = order.items.order_by(AcItem.name)
    assert [i.name for i in await ordered.fetch_all()] == ["a", "b"]
    narrowed: Any = order.items.filter(name="a")
    assert await narrowed.count() == 1
    selected: Any = order.items.select(lambda i: i.name == "b")
    assert await selected.count() == 1
    where: Any = order.items.where(lambda i: i.name == "b")
    assert await where.count() == 1
    page: Any = order.tags.page(1)
    assert [t.name for t in await page.fetch_all()] == ["x"]


async def test_remove_and_clear(db: AsyncDatabase) -> None:
    async with db_session:
        order = _order()
        x, y = AcTag(name="x"), AcTag(name="y")
        await order.tags.aadd(x, y)
        await order.items.acreate(name="a")
        first, second = AcNote(), AcNote()
        await order.notes.aadd(first, second)
    async with db_session:
        order = await _loaded(db)
        (tag,) = await db.aselect(AcTag).filter(name="x").fetch_all()
        await order.tags.aremove(tag)
        assert not await order.tags.acontains(tag)
        assert await order.tags.acount() == 1
        await order.items.aremove(await order.items.aload())  # required: deleted
        note = (await order.notes.aload())[0]
        await order.notes.aremove(note)  # optional: kept
    assert (await _count(db, "acitem"), await _count(db, "acnote")) == (0, 2)
    async with db_session:
        order = await _loaded(db)
        await order.tags.aclear()
        await order.notes.aclear()
        assert await order.notes.ais_empty()
    assert await _count(db, "acorder_actag") == 0
    assert await _count(db, "actag") == 2


async def test_unsaved_owner_has_nothing(db: AsyncDatabase) -> None:
    async with db_session:
        await db.asave(AcNote())  # refers to nothing
    async with db_session:
        (note,) = await db.aselect(AcNote).fetch_all()
        order = _order()
        # None of these saves the owner, or touches the rows referring to nothing
        assert await order.notes.aload() == []
        assert await order.notes.acount() == 0
        assert not await order.notes.acontains(note)
        assert not await order.notes.acontains(AcNote())
        await order.notes.aremove(note)
        await order.tags.aremove()
        await order.notes.aclear()
        query: Any = order.notes.select()
        assert await query.fetch_all() == []
        assert await order.notes.ais_empty()


def test_unsaved_owner_on_a_sync_database() -> None:
    db = Database(entities=ENTITIES)
    db.bind("sqlite", ":memory:")
    db.generate_mapping(create_tables=True)
    with db_session:
        AcNote()
    with db_session:
        note = db.select(AcNote).fetch_one()
        assert note is not None
        order = _order()
        assert order.notes.load() == []
        assert order.notes.count() == 0
        assert note not in order.notes
        order.notes.remove(note)
        order.notes.clear()
        assert order.notes.select().fetch_all() == []
    assert db.select_raw("SELECT COUNT(*) AS n FROM acnote") == [{"n": 1}]
    db.close()


async def test_add_stored_items(db: AsyncDatabase) -> None:
    async with db_session:
        order, note = _order(), AcNote()
        await db.asave(note)
        await order.notes.aadd(note)  # already stored: updated, not inserted
        assert await order.notes.acontains(note)
    assert await _count(db, "acnote") == 1


async def test_drop_join_table(db: AsyncDatabase) -> None:
    async with db_session:
        order = _order()
        await order.tags.aadd(AcTag(name="x"))
    order = await _loaded(db)
    with pytest.raises(RuntimeError, match="not empty"):
        await order.tags.adrop_table()
    await order.tags.adrop_table(with_all_data=True)
    with pytest.raises(RuntimeError, match="only valid for many-to-many"):
        await order.items.adrop_table()


async def test_sync_calls_name_the_async_one(db: AsyncDatabase) -> None:
    async with db_session:
        order = _order()
        await order.tags.aadd(AcTag(name="x"))
    order = await _loaded(db)
    (tag,) = await db.aselect(AcTag).fetch_all()
    tags = order.tags
    for call, instead in (
        (lambda: tags.add(tag), "aadd"),
        (lambda: tags.remove(tag), "aremove"),
        (tags.clear, "aclear"),
        (tags.create, "acreate"),
        (tags.drop_table, "adrop_table"),
        (tags.count, "acount"),
        (tags.is_empty, "ais_empty"),
        (tags.load, "aload"),
        (lambda: list(tags), "aload"),
        (lambda: tag in tags, "acontains"),
    ):
        with pytest.raises(TypeError, match=instead):
            call()


async def test_async_calls_on_a_sync_database_name_the_sync_one() -> None:
    db = Database(entities=ENTITIES)
    db.bind("sqlite", ":memory:")
    db.generate_mapping(create_tables=True)
    with db_session:
        order = _order()
        order.tags.add(AcTag(name="x"))
    for call in (order.tags.aadd, order.tags.aclear, order.tags.aload, order.tags.acount):
        with pytest.raises(TypeError, match="belongs to a Database"):
            await call()
    db.close()


class AcNode(Entity):
    """A tree whose data may, wrongly, run in a circle."""

    label: Req[str] = Req()
    parent: Single[AcNode] = Single(nullable=True, reverse="children", cascade_delete=True)
    children: Set[AcNode] = Set(reverse="parent")


class AcBlog(Entity):
    """Holds the key of the one-to-one."""

    post: Single[AcPost] = Single(reverse="blog")
    deleted: list[int] = []  # noqa: RUF012 -- filled by the hook

    def before_delete(self) -> None:
        AcBlog.deleted.append(self.id)


class AcPost(Entity):
    blog: Single[AcBlog] = Single(reverse="post", cascade_delete=True)


async def _cascade_db(entities: list[type[Entity]]) -> AsyncDatabase:
    database = AsyncDatabase(entities=entities)
    await database.bind("sqlite", ":memory:")
    await database.generate_mapping(create_tables=True)
    return database


async def test_delete_cascades_and_runs_hooks(db: AsyncDatabase) -> None:
    async with db_session:
        order = _order()
        await order.items.acreate(name="a")
        await order.tags.acreate(name="x")
        await order.notes.acreate()
    async with db_session:
        await db.adelete_instance(await _loaded(db))
    counts = [await _count(db, t) for t in ("acorder", "acitem", "acorder_actag", "acnote")]
    assert counts == [0, 0, 0, 1]
    (note,) = await db.aselect(AcNote).fetch_all()
    assert note.order is None


async def test_delete_in_a_circle() -> None:
    database = await _cascade_db([AcNode])
    async with db_session:
        first = AcNode(label="a")
        await database.aflush()
        second = AcNode(label="b", parent=first)
        await database.aflush()
        first.parent = second
    async with db_session:
        await database.adelete_instance((await database.aselect(AcNode).fetch_all())[0])
    assert await _count(database, "acnode") == 0
    await database.close()


async def test_delete_one_to_one_from_the_side_without_the_key() -> None:
    database = await _cascade_db([AcBlog, AcPost])
    assert "post_id" in database._schema["acblog"].column_names()
    AcBlog.deleted.clear()
    async with db_session:
        AcBlog(post=AcPost())
    async with db_session:
        (post,) = await database.aselect(AcPost).fetch_all()
        await database.adelete_instance(post)
    assert AcBlog.deleted == [1]
    assert await _count(database, "acblog") == 0
    await database.close()
