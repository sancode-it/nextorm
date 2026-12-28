"""Columns and conditions behind relations, shared by the DDL and the runtime.

A primary key, and therefore every reference to it, may span several columns.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any, cast

from nextorm.fields import RelationKind
from nextorm.sql.nodes import BinOp, ColumnRef, Param, RowRef

if TYPE_CHECKING:
    from collections.abc import Sequence

    from nextorm.entity import Entity, RelationInfo


@dataclasses.dataclass(frozen=True)
class JoinTable:
    """The join table of a many-to-many relation, seen from its owner."""

    name: str
    owner_columns: tuple[str, ...]  # hold the key of the owning entity
    target_columns: tuple[str, ...]  # hold the key of the related entity


def pk_columns(entity_cls: type[Entity]) -> tuple[str, ...]:
    """Return the primary-key columns of *entity_cls*, in key order."""
    columns: list[str] = []
    for name in entity_cls._pk_fields_:
        if name in entity_cls._fields_:
            columns.append(entity_cls._fields_[name].spec.column or name)
        else:
            columns.append(entity_cls._relations_[name].spec.column or f"{name}_id")
    return tuple(columns)


def fk_columns(ri: RelationInfo, target_cls: type[Entity]) -> tuple[str, ...]:
    """Return the foreign-key columns of the to-one relation *ri*."""
    pk = target_cls._pk_fields_
    if ri.spec.columns and len(ri.spec.columns) == max(len(pk), 1):
        return tuple(ri.spec.columns)
    if len(pk) > 1:
        from nextorm.entity import _derive_composite_fk_cols  # noqa: PLC0415

        return tuple(_derive_composite_fk_cols(ri.name, target_cls))
    return (ri.spec.column or f"{ri.name}_id",)


def key_values(pk: Any) -> tuple[Any, ...]:
    """Return a primary-key value, scalar or composite, as a tuple."""
    # Via Sequence: mypy and pyright disagree on what isinstance() narrows to
    return tuple(cast("Sequence[Any]", pk)) if isinstance(pk, tuple) else (pk,)


def fk_values(ri: RelationInfo, pk: object) -> list[tuple[str, Any]]:
    """Return ``(column, value)`` pairs storing the key *pk* in the relation *ri*."""
    from nextorm.entity import _resolve_entity_target  # noqa: PLC0415

    target = _resolve_entity_target(ri.spec.target)
    columns = fk_columns(ri, target) if target is not None else (ri.spec.column or f"{ri.name}_id",)
    values = (None,) * len(columns) if pk is None else key_values(pk)
    return list(zip(columns, values, strict=False))


def columns_ref(columns: Sequence[str], table: str | None = None) -> ColumnRef | RowRef:
    """Return the node standing for *columns*, compared as one value."""
    refs = tuple(ColumnRef(c, table) for c in columns)
    return refs[0] if len(refs) == 1 else RowRef(refs)


def match(columns: Sequence[str], pk: object, table: str | None = None) -> BinOp:
    """Return the condition that *columns* hold the key *pk*."""
    value = Param(value=pk)
    return BinOp(columns_ref(columns, table), "=", value)


def match_any(columns: Sequence[str], keys: Sequence[object], table: str | None = None) -> BinOp:
    """Return the condition that *columns* hold one of *keys*."""
    return BinOp(columns_ref(columns, table), "IN", Param(value=list(keys)))


def join_on(
    columns: Sequence[str], table: str, other_columns: Sequence[str], other_table: str
) -> BinOp:
    """Return the condition joining *columns* of *table* to those of *other_table*."""
    return BinOp(columns_ref(columns, table), "=", columns_ref(other_columns, other_table))


def join_name(root: type[Entity], path: Sequence[str]) -> str:
    """Return the name in SQL of the table that the relations *path* lead to.

    Two paths from *root* may end at the same table and must not share a join.
    The shortest one, taking the first declared among equals, is known by the
    table name and every other one by its path.  This depends on the entities
    alone, so filtering and ordering agree on it.
    """
    from nextorm.entity import _resolve_entity_target  # noqa: PLC0415

    target: Any = root
    for step in path:
        target = _resolve_entity_target(target._relations_[step].spec.target)
    table = cast("str", target._table_name_)
    queue: list[tuple[Any, tuple[str, ...]]] = [(root, ())]
    seen = {root._table_name_}
    for current, steps in queue:  # grows while iterating: breadth first
        for name, ri in current._relations_.items():
            found = _resolve_entity_target(ri.spec.target)
            if ri.spec.kind != RelationKind.SINGLE or found is None:
                continue
            if found._table_name_ in seen:
                continue
            if found._table_name_ == table:
                if (*steps, name) == tuple(path):
                    return table
                return "__".join((root._table_name_, *path))
            seen.add(found._table_name_)
            queue.append((found, (*steps, name)))
    return "__".join((root._table_name_, *path))


def back_set(
    owner_cls: type[Entity], ri: RelationInfo, target_cls: type[Entity]
) -> RelationInfo | None:
    """Return the ``Set`` on *target_cls* forming a many-to-many with *ri*, if any."""
    from nextorm.entity import _matches_entity  # noqa: PLC0415

    reverse = ri.spec.reverse
    if reverse is not None:
        back = target_cls._relations_.get(reverse)
        return back if back is not None and back.spec.kind == RelationKind.SET else None
    candidates = [
        r
        for r in target_cls._relations_.values()
        if r.spec.kind == RelationKind.SET and _matches_entity(r.spec.target, owner_cls)
    ]
    # A relation of an entity with itself is its own back side only if it is alone
    others = [r for r in candidates if not (owner_cls is target_cls and r.name == ri.name)]
    return next(iter(others or candidates), None)


def back_single(
    owner_cls: type[Entity], ri: RelationInfo, target_cls: type[Entity]
) -> RelationInfo | None:
    """Return the to-one relation on *target_cls* behind the ``Set`` *ri*."""
    from nextorm.entity import _matches_entity  # noqa: PLC0415

    if ri.spec.reverse is not None:
        back = target_cls._relations_.get(ri.spec.reverse)
        if back is not None and back.spec.kind == RelationKind.SINGLE:
            return back
    return next(
        (
            r
            for r in target_cls._relations_.values()
            if r.spec.kind == RelationKind.SINGLE and _matches_entity(r.spec.target, owner_cls)
        ),
        None,
    )


def _override(columns: list[str] | None, column: str | None, size: int) -> tuple[str, ...] | None:
    """Return the user's column names, if they name all *size* key columns."""
    if columns and len(columns) == size:
        return tuple(columns)
    return (column,) if column and size == 1 else None


def join_table(owner_cls: type[Entity], ri: RelationInfo, target_cls: type[Entity]) -> JoinTable:
    """Return the layout of the join table of the many-to-many relation *ri*.

    Both sides of the relation describe the same table, so the names given on
    either of them count.
    """
    back = back_set(owner_cls, ri, target_cls)
    assert back is not None, f"{ri.name!r} is not a many-to-many relation"
    owner_table, target_table = owner_cls._table_name_, target_cls._table_name_
    itself = owner_cls is target_cls
    name = ri.spec.table or back.spec.table
    if name is None:
        # "a_a" would not do for an entity related to itself, "a" is its own table
        first = min(ri.name, back.name)
        name = f"{owner_table}_{first}" if itself else "_".join(sorted([owner_table, target_table]))

    def side(
        entity_cls: type[Entity], mine: RelationInfo, other: RelationInfo, suffix: str
    ) -> tuple[str, ...]:
        keys = pk_columns(entity_cls)
        given = _override(mine.spec.columns, mine.spec.column, len(keys)) or _override(
            other.spec.reverse_columns, other.spec.reverse_column, len(keys)
        )
        if given:
            return given
        table = entity_cls._table_name_
        names = [f"{table}_id"] if len(keys) == 1 else [f"{table}_{key}" for key in keys]
        return tuple(n + suffix for n in names)

    # For an entity related to itself, tell the two sides apart by relation name
    swapped = itself and (back.name < ri.name)
    owner_suffix, target_suffix = ("_2", "") if swapped else ("", "_2" if itself else "")
    return JoinTable(
        name=name,
        owner_columns=side(owner_cls, ri, back, owner_suffix),
        target_columns=side(target_cls, back, ri, target_suffix),
    )
