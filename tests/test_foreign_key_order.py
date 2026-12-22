"""Composite foreign keys and dependency-ordered table DDL."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

from nextorm import Database, Entity, PrimaryKey, Req, Set, Single
from nextorm.migrations import makemigrations, migrate
from nextorm.schema.builder import build_schema
from nextorm.schema.core import ForeignKey, Table
from nextorm.schema.ddl import MariaDBRenderer, PostgresRenderer, SQLiteRenderer
from nextorm.schema.diff import DropTable, diff_schemas
from nextorm.schema.order import sort_tables

if TYPE_CHECKING:
    from pathlib import Path


class FkoShop(Entity):
    _table_ = "fko_shops"
    code: Req[str] = Req(8)
    _pk_ = PrimaryKey("code")


class FkoOrder(Entity):
    shop: Single[FkoShop] = Single()
    number: Req[int] = Req()
    items: Set[FkoItem] = Set(reverse="order")
    _pk_ = PrimaryKey("shop", "number")


class FkoItem(Entity):
    order: Single[FkoOrder] = Single(reverse="items")


class FkoLink(Entity):
    """PK part referencing a composite primary key."""

    order: Single[FkoOrder] = Single()
    n: Req[int] = Req()
    _pk_ = PrimaryKey("order", "n")


class FkoLinkRef(Entity):
    link: Single[FkoLink] = Single()


# Listed so that every table comes before the tables it references
ENTITIES: list[type[Entity]] = [FkoItem, FkoOrder, FkoShop]


def _table(name: str, *refs: str) -> Table:
    return Table(
        name=name,
        foreign_keys=[ForeignKey(f"fk_{name}__{ref}", f"{ref}_id", ref) for ref in refs],
    )


def _migration_tables(path: Path) -> list[str]:
    """Return the tables a migration file creates or drops, in order."""
    return re.findall(r'TABLE IF (?:NOT )?EXISTS \\"(\w+)', path.read_text())


def _sqlite_db(path: str = ":memory:") -> Database:
    db = Database(entities=ENTITIES)
    db.bind("sqlite", path)
    return db


class TestCompositeForeignKey:
    def test_one_constraint_over_all_columns(self) -> None:
        (fk,) = build_schema(ENTITIES)["fkoitem"].foreign_keys
        assert fk.name == "fk_fkoitem__order"
        assert fk.columns == ("order_shop_id", "order_number")
        assert fk.ref_table == "fkoorder"
        assert fk.ref_columns == ("shop_id", "number")

    def test_single_column_accessors(self) -> None:
        fk = ForeignKey("fk_a__b", "b_id", "b")
        assert (fk.columns, fk.ref_columns) == (("b_id",), ("id",))

    def test_string_target_uses_table_name_and_pk_type(self) -> None:
        table = build_schema(ENTITIES)["fkoorder"]
        assert table.foreign_keys[0].ref_table == "fko_shops"
        column = table.get_column("shop_id")
        assert column is not None
        assert (column.py_type, column.max_len) == (str, 8)

    def test_pk_relation_to_composite_key_keeps_int_placeholder(self) -> None:
        schema = build_schema([*ENTITIES, FkoLink, FkoLinkRef])
        column = schema["fkolinkref"].get_column("link_order_id")
        assert column is not None
        assert column.py_type is int

    def test_rendered_clause(self) -> None:
        sql = PostgresRenderer().create_table(build_schema(ENTITIES)["fkoitem"])
        assert (
            'FOREIGN KEY ("order_shop_id", "order_number")'
            ' REFERENCES "fkoorder" ("shop_id", "number")'
        ) in sql


class TestSortTables:
    def test_referenced_tables_come_first(self) -> None:
        tables = [_table("a", "b", "c"), _table("b", "c"), _table("c", "c", "external")]
        ordered, cyclic = sort_tables(tables)
        assert [t.name for t in ordered] == ["c", "b", "a"]
        assert cyclic == []

    def test_reports_the_key_closing_a_cycle(self) -> None:
        ordered, cyclic = sort_tables([_table("a", "b"), _table("b", "a")])
        assert [t.name for t in ordered] == ["b", "a"]
        assert [(name, fk.name) for name, fk in cyclic] == [("b", "fk_b__a")]


class TestRenderers:
    def test_sqlite_keeps_cycles_inline(self) -> None:
        tables = [_table("a", "b"), _table("b", "a")]
        statements = SQLiteRenderer().create_tables(tables)
        assert len(statements) == 2
        assert all("FOREIGN KEY" in s for s in statements)
        assert all(s.startswith("DROP TABLE") for s in SQLiteRenderer().drop_tables(tables))

    @pytest.mark.parametrize("renderer", [PostgresRenderer(), MariaDBRenderer()])
    def test_cycle_is_closed_after_creation(
        self, renderer: PostgresRenderer | MariaDBRenderer
    ) -> None:
        tables = [_table("a", "b"), _table("b", "a")]
        create_b, create_a, add_fk = renderer.create_tables(tables)
        assert "FOREIGN KEY" not in create_b
        assert "FOREIGN KEY" in create_a
        assert "fk_b__a" in add_fk
        assert "IF NOT EXISTS" in add_fk

        drop_fk, drop_a, drop_b = renderer.drop_tables(tables)
        assert "fk_b__a" in drop_fk
        assert drop_a == renderer.drop_table("a")
        assert drop_b == renderer.drop_table("b")

    def test_base_renderer_requires_hooks_for_late_keys(self) -> None:
        renderer = SQLiteRenderer()
        with pytest.raises(NotImplementedError):
            renderer.add_foreign_key("a", ForeignKey("fk_a__b", "b_id", "b"))
        with pytest.raises(NotImplementedError):
            renderer.drop_foreign_key("a", "fk_a__b")

    def test_render_all_orders_drops(self) -> None:
        current = {"a": _table("a"), "b": _table("b", "a")}
        statements = PostgresRenderer().render_all(diff_schemas(current, {}))
        assert statements == ['DROP TABLE IF EXISTS "b"', 'DROP TABLE IF EXISTS "a"']

    def test_render_all_accepts_drop_without_table(self) -> None:
        assert PostgresRenderer().render_all([DropTable("a")]) == ['DROP TABLE IF EXISTS "a"']


class TestDatabase:
    def test_create_and_drop_follow_dependencies(self) -> None:
        db = _sqlite_db()
        db.generate_mapping(create_tables=True)
        created = [s.split('"')[1] for s in db.get_ddl()]
        assert created == ["fko_shops", "fkoorder", "fkoitem"]
        db.drop_all_tables()
        db.close()

    def test_migrations(self, tmp_path: Path) -> None:
        db = _sqlite_db()
        db.generate_mapping()
        first = makemigrations(db, directory=tmp_path)
        assert first is not None
        assert _migration_tables(first) == ["fko_shops", "fkoorder", "fkoitem"]
        assert migrate(db, directory=tmp_path) == [first.name]
        db.close()

        # Remove all entities: the snapshot's keys determine the drop order
        empty = Database(entities=[FkoShop])
        empty.bind("sqlite", ":memory:")
        empty.generate_mapping()
        second = makemigrations(empty, directory=tmp_path)
        assert second is not None
        assert _migration_tables(second) == ["fkoitem", "fkoorder"]
        empty.close()
