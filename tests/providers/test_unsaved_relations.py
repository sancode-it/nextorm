"""Linking objects that are not saved yet, and prefetching by attribute.

Runs on SQLite, PostgreSQL and MariaDB; the servers are skipped when not
reachable.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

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
from tests.providers.servers import connect_kwargs, mapped_database

if TYPE_CHECKING:
    from collections.abc import Generator


class UnsAuthor(Entity):
    name: Req[str] = Req()
    posts: Set[UnsPost] = Set(reverse="author")


class UnsPost(Entity):
    title: Req[str] = Req()
    author: Single[UnsAuthor] = Single(reverse="posts")
    tags: Set[UnsTag] = Set(reverse="posts")
    comments: Set[UnsComment] = Set(reverse="post")


class UnsTag(Entity):
    name: Req[str] = Req()
    posts: Set[UnsPost] = Set(reverse="tags")


class UnsComment(Entity):
    post: Single[UnsPost] = Single(reverse="comments")


class UnsShop(Entity):
    name: Req[str] = Req()


class UnsOrder(Entity):
    """A composite key holding an id that is generated on insert."""

    shop: Single[UnsShop] = Single()
    number: Req[int] = Req()
    items: Set[UnsItem] = Set(reverse="order")
    _pk_ = PrimaryKey("shop", "number")


class UnsItem(Entity):
    order: Single[UnsOrder] = Single(reverse="items")


ENTITIES: list[type[Entity]] = [UnsAuthor, UnsPost, UnsTag, UnsComment, UnsShop, UnsOrder, UnsItem]


@pytest.fixture(params=["sqlite", "postgres", "mariadb"])
def provider(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def db(provider: str) -> Generator[Database, None, None]:
    yield from mapped_database(provider, ENTITIES)


def _count(db: Database, table: str) -> int:
    return int(db.select_raw(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"])


def test_add_many_to_many_with_new_objects(db: Database) -> None:
    with db_session:
        post = UnsPost(title="t", author=UnsAuthor(name="a"))
        post.tags.add(UnsTag(name="x"), UnsTag(name="y"))
    assert (_count(db, "unsauthor"), _count(db, "unspost"), _count(db, "unstag")) == (1, 1, 2)
    assert _count(db, "unspost_unstag") == 2


def test_add_one_to_many_with_new_owner(db: Database) -> None:
    with db_session:
        author = UnsAuthor(name="a")
        author.posts.add(UnsPost(title="t", author=author))
        post = next(iter(author.posts))
        post.comments.add(UnsComment(post=post))
    assert (_count(db, "unsauthor"), _count(db, "unspost"), _count(db, "unscomment")) == (1, 1, 1)


@pytest.mark.parametrize("through_add", [True, False])
def test_new_composite_key_with_a_generated_part(db: Database, through_add: bool) -> None:
    with db_session:
        order = UnsOrder(shop=UnsShop(name="s"), number=1)
        item = UnsItem(order=order)
        if through_add:
            order.items.add(item)
    stored = db.select(UnsItem).prefetch(UnsItem.order).fetch_all()
    assert [(i.order.shop.name, i.order.number) for i in stored] == [("s", 1)]


def test_prefetch_by_attribute(db: Database) -> None:
    with db_session:
        post = UnsPost(title="t", author=UnsAuthor(name="a"))
        post.comments.add(UnsComment(post=post))
    posts = db.select(UnsPost).prefetch(UnsPost.author, UnsPost.comments).fetch_all()
    assert [(p.author.name, len(p.comments)) for p in posts] == [("a", 1)]


def test_prefetch_refuses_an_attribute_of_another_entity(db: Database) -> None:
    with pytest.raises(ValueError, match="only relations of 'UnsPost'"):
        db.select(UnsPost).prefetch(UnsComment.post)
    with pytest.raises(ValueError, match="Cannot determine relation name"):
        db.select(UnsPost).prefetch(UnsPost.title)


def test_add_when_a_hook_already_saved_the_object(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    with db_session:
        author = UnsAuthor(name="a")
        post = UnsPost(title="t", author=author)
        # Inserting the author saves the post too, before add() gets back to it
        monkeypatch.setattr(author, "after_insert", lambda: db.save(post))
        post.tags.add(UnsTag(name="x"))
    assert (_count(db, "unspost"), _count(db, "unspost_unstag")) == (1, 1)


async def test_async_collections_refuse_changes(db: Database, provider: str) -> None:
    with db_session:
        UnsPost(title="t", author=UnsAuthor(name="a"))
    if provider == "sqlite":
        return  # a second connection to ":memory:" is another database
    adb = AsyncDatabase(entities=ENTITIES)
    await adb.bind(provider, **connect_kwargs(provider))
    await adb.generate_mapping()
    db.close()  # entity lookup takes the first matching database
    (post,) = await adb.aselect(UnsPost).prefetch(UnsPost.tags).fetch_all()
    for change in (post.tags.add, post.tags.remove, post.tags.clear, post.tags.drop_table):
        with pytest.raises(TypeError, match="AsyncDatabase"):
            change()
    await adb.close()
