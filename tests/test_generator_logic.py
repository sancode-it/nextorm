"""Lambdas and generators select the same rows as Python would."""

# ruff: noqa: E501, B009, SIM201, SIM208 -- the conditions are written as users may write them

from __future__ import annotations

import random
from typing import TYPE_CHECKING, Any

import pytest

from nextorm import (
    AsyncDatabase,
    Database,
    DecompileError,
    Entity,
    Opt,
    Req,
    Set,
    Single,
    db_session,
    select,
)
from nextorm._boolean import negate
from nextorm.generators import _decompile_condition
from nextorm.sql.nodes import BinOp, ColumnRef, Literal, UnaryOp

if TYPE_CHECKING:
    from collections.abc import Callable, Generator


class LgRow(Entity):
    a: Req[int] = Req()
    b: Req[int] = Req()
    c: Req[int] = Req()
    flag: Req[bool] = Req()
    note: Opt[int] = Opt()


class LgAuthor(Entity):
    name: Req[str] = Req()
    wrote: Set[LgDoc] = Set(reverse="author")
    edited: Set[LgDoc] = Set(reverse="editor")
    boss: Single[LgAuthor] = Single(reverse="staff", nullable=True)
    staff: Set[LgAuthor] = Set(reverse="boss")


class LgDoc(Entity):
    author: Single[LgAuthor] = Single(reverse="wrote")
    editor: Single[LgAuthor] = Single(reverse="edited", nullable=True)


# Read by the queries as variables of the enclosing module
ON = True
OFF = False
NOTHING = None
_current_db: Database | None = None


@pytest.fixture(scope="module")
def rows() -> Generator[list[LgRow], None, None]:
    global _current_db  # noqa: PLW0603 -- select() looks for a module-level database
    db = Database(entities=[LgRow, LgAuthor, LgDoc])
    db.bind("sqlite", ":memory:")
    db.generate_mapping(create_tables=True)
    with db_session:
        for a in (0, 1, 2):
            for b in (0, 1, 2):
                for c in (0, 1):
                    for flag in (True, False):
                        for note in (None, 1):
                            LgRow(a=a, b=b, c=c, flag=flag, note=note)
    with db_session:
        zed = LgAuthor(name="zed")
        db.flush()
        ann = LgAuthor(name="ann", boss=zed)
        bob = LgAuthor(name="bob")
        LgDoc(author=ann, editor=bob)
        LgDoc(author=bob, editor=ann)
        LgDoc(author=zed)
    _current_db = db
    yield db.select(LgRow).fetch_all()
    _current_db = None
    db.close()


_ATOMS = (
    "r.a == 1",
    "r.b == 2",
    "r.c == 0",
    "r.a != r.b",
    "r.a < 2",
    "r.flag",
    "r.note is None",
    "r.note is not None",
    "r.a in (0, 2)",
    "r.b not in (1,)",
    "0 < r.a < 2",
    "r.a <= r.b <= 1",
    "ON",
    "OFF",
    "NOTHING is None",
    "NOTHING is not None",
)


def _expression(rnd: random.Random, depth: int) -> str:
    if depth == 0 or rnd.random() < 0.3:
        return rnd.choice(_ATOMS)
    joiner = rnd.choice(["and", "or", "not"])
    if joiner == "not":
        return f"not ({_expression(rnd, depth - 1)})"
    parts = [_expression(rnd, depth - 1) for _ in range(rnd.choice([2, 2, 3]))]
    return "(" + f" {joiner} ".join(parts) + ")"


def _db() -> Database:
    assert _current_db is not None
    return _current_db


def _ids(query: Any) -> set[int]:
    return {row.id for row in query.fetch_all()}


@pytest.mark.parametrize("seed", range(3))
def test_random_conditions_match_python(rows: list[LgRow], seed: int) -> None:
    rnd = random.Random(seed)  # noqa: S311
    for _ in range(150):
        condition = _expression(rnd, rnd.choice([2, 3, 4]))
        scope = dict(globals(), db=_db())
        # eval() only ever sees the expressions built above
        wanted = {r.id for r in rows if eval(condition, scope, {"r": r})}  # noqa: S307
        generator = eval(f"select(r for r in LgRow if {condition})", scope)  # noqa: S307
        assert _ids(generator) == wanted, condition
        where = eval(f"db.select(LgRow).where(lambda r: {condition})", scope)  # noqa: S307
        assert _ids(where) == wanted, condition


_RELATION_CASES: list[tuple[Callable[[], Any], set[str]]] = [
    (lambda: select(d for d in LgDoc if d.author.name == "ann" and d.editor.name == "bob"), {"ann"}),
    (lambda: select(d for d in LgDoc if d.editor is None or d.editor.name == "bob"), {"ann", "zed"}),
    (
        lambda: select(d for d in LgDoc if d.author.name == "zed" or d.editor.name == "ann"),
        {"zed", "bob"},
    ),
    (
        lambda: select(d for d in LgDoc if not (d.editor is not None and d.editor.name == "ann")),
        {"ann", "zed"},
    ),
    (lambda: select(d for d in LgDoc if d.editor), {"ann", "bob"}),
    (lambda: select(d for d in LgDoc if not d.editor), {"zed"}),
    (lambda: select(d for d in LgDoc if d.author.boss.name == "zed"), {"ann"}),
    (lambda: select(d for d in LgDoc if d.author.boss.boss.name == "zed"), set()),
]


@pytest.mark.parametrize(("query", "authors"), _RELATION_CASES)
def test_relation_conditions(rows: list[LgRow], query: Callable[[], Any], authors: set[str]) -> None:
    with db_session:
        assert {d.author.name for d in query().fetch_all()} == authors


def test_order_by_keeps_rows_and_separates_paths(rows: list[LgRow]) -> None:
    with db_session:
        ordered = (
            _db()
            .select(LgDoc)
            .where(lambda d: d.author.name != "nobody")
            .order_by(lambda d: d.editor.name)
            .fetch_all()
        )
        assert [d.author.name for d in ordered] == ["zed", "bob", "ann"]


def test_reference_of_an_entity_to_itself(rows: list[LgRow]) -> None:
    with db_session:
        assert [a.name for a in select(a for a in LgAuthor if a.boss.name == "zed").fetch_all()] == [
            "ann"
        ]


def test_row_and_related_entity_as_conditions(rows: list[LgRow]) -> None:
    assert len(select(r for r in LgRow if r).fetch_all()) == len(rows)
    with db_session:
        assert [d.author.name for d in select(d for d in LgDoc if d.author.boss).fetch_all()] == [
            "ann"
        ]


def test_without_an_entity_a_name_is_a_column() -> None:
    predicate: Callable[[Any], object] = lambda r: not r.active  # noqa: E731
    condition, joins = _decompile_condition(predicate.__code__, {})
    assert joins == []
    assert condition == BinOp(ColumnRef("active"), "!=", Literal(value=True))


def test_negate() -> None:
    like = BinOp(ColumnRef("a"), "LIKE", Literal(value="x%"))
    assert negate(like) == UnaryOp("NOT", like)
    assert negate(negate(like)) == like
    less = BinOp(ColumnRef("a"), "<", Literal(value=1))
    assert negate(less) == BinOp(less.left, ">=", less.right)


def test_collection_as_condition_is_refused(rows: list[LgRow]) -> None:
    with pytest.raises(DecompileError, match="Cannot use the collection"):
        select(a for a in LgAuthor if a.wrote)


def test_column_method_as_condition_is_refused(rows: list[LgRow]) -> None:
    with pytest.raises(DecompileError, match="column method"):
        select(a for a in LgAuthor if a.name.upper())


def test_conditional_expression_is_refused(rows: list[LgRow]) -> None:
    with pytest.raises(DecompileError, match="Unsupported condition"):
        select(r for r in LgRow if (r.a == 1 if r.b == 1 else r.c == 1))


def test_where_does_not_drop_a_part_of_a_condition(rows: list[LgRow]) -> None:
    with pytest.raises(DecompileError):
        _db().select(LgRow).where(lambda r: r.a == 1 and undefined_name(r))  # type: ignore[name-defined]  # noqa: F821


async def test_async_where_compares_relations() -> None:
    db = AsyncDatabase(entities=[LgAuthor, LgDoc])
    await db.bind("sqlite", ":memory:")
    await db.generate_mapping(create_tables=True)
    async with db_session:
        author = LgAuthor(name="x")
        await db.asave(author)
        await db.asave(LgDoc(author=author))
    query = db.aselect(LgDoc).where(lambda d: d.author == author)
    assert len(await query.fetch_all()) == 1
    with pytest.raises(DecompileError):
        db.aselect(LgDoc).where(lambda d: d.author == author and undefined_name(d))  # type: ignore[name-defined]  # noqa: F821
    await db.close()
