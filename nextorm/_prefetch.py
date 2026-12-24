"""Batch loading of relations, shared by the sync and the async query sets."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from nextorm._relations import (
    back_set,
    back_single,
    fk_columns,
    join_table,
    key_values,
    match_any,
    pk_columns,
)
from nextorm.fields import RelationKind
from nextorm.sql.nodes import ColumnRef, Select

if TYPE_CHECKING:
    from collections.abc import Generator, Sequence

    from nextorm.entity import Entity, RelationInfo
    from nextorm.schema.core import Table

#: ``(entity, condition)`` asks for the entities matching the condition,
#: ``(None, select)`` for the rows of the statement.
type Request = tuple[type[Entity] | None, Any]
type Plan = Generator[Request, list[Any], None]


def _norm(key: object) -> tuple[str, ...]:
    """Make keys comparable whether they come from an entity or from a raw row."""
    return tuple(str(value) for value in key_values(key))


def relation_names(entity_cls: type[Entity], attrs: Sequence[object]) -> list[str]:
    """Return the relation names given to ``prefetch()`` as names or attributes."""
    from nextorm.expr import ColumnExpr  # noqa: PLC0415

    names: list[str] = []
    for attr in attrs:
        if isinstance(attr, str):
            names.append(attr)
            continue
        if isinstance(attr, ColumnExpr):  # a Single accessed on the class
            name = attr.relation_name
            if name is not None and attr.table_name != entity_cls._table_name_:
                raise ValueError(
                    f"Cannot prefetch {name!r} of table {attr.table_name!r}: only relations "
                    f"of {entity_cls.__name__!r} itself can be prefetched."
                )
        else:
            name = cast("str | None", getattr(attr, "name", None))
        if name is None:
            raise ValueError(f"Cannot determine relation name from {attr!r}.")
        names.append(name)
    return names


def prefetch_plan(
    database: Any,
    entity_cls: type[Entity],
    names: Sequence[str],
    results: Sequence[Entity],
) -> Plan:
    """Load the relations *names* of *results*, yielding the queries to run."""
    from nextorm.entity import _resolve_entity_target  # noqa: PLC0415

    if not results or not entity_cls._pk_fields_:
        return
    for name in names:
        ri = entity_cls._relations_.get(name)
        if ri is None:
            raise ValueError(f"Entity {entity_cls.__name__!r} has no relation {name!r}.")
        target = _resolve_entity_target(ri.spec.target)
        if target is None or not target._pk_fields_:
            continue  # nothing can be loaded
        if ri.spec.kind != RelationKind.SET:
            table = database._schema[entity_cls._table_name_]
            yield from _single(table, ri, target, results)
        elif back_set(entity_cls, ri, target) is not None:
            yield from _many_to_many(database, entity_cls, ri, target, results)
        else:
            yield from _one_to_many(database, entity_cls, ri, target, results)


def _single(table: Table, ri: RelationInfo, target: type[Entity], results: Sequence[Entity]) -> Plan:
    from nextorm.database import _get_pk_val  # noqa: PLC0415

    if not set(fk_columns(ri, target)) <= set(table.column_names()):
        return  # the other side of a one-to-one holds the key: load on access
    keys = [vars(obj).get(f"_{ri.name}_id") for obj in results]
    wanted = list(dict.fromkeys(k for k in keys if k is not None))
    related: dict[tuple[str, ...], Entity] = {}
    if wanted:
        found = yield target, match_any(pk_columns(target), wanted)
        related = {_norm(_get_pk_val(obj)): obj for obj in found}
    for obj, key in zip(results, keys, strict=True):
        vars(obj)[f"_{ri.name}_obj"] = None if key is None else related.get(_norm(key))


def _attach(
    database: Any,
    ri: RelationInfo,
    results: Sequence[Entity],
    loaded: dict[tuple[str, ...], list[Entity]],
) -> None:
    """Give every result a collection already holding its related entities."""
    from nextorm.collection import RelatedCollection  # noqa: PLC0415
    from nextorm.database import _get_pk_val  # noqa: PLC0415

    for obj in results:
        collection: RelatedCollection[Any] = RelatedCollection(obj, ri, database)
        collection._cache = loaded.get(_norm(_get_pk_val(obj)), [])
        vars(obj)[f"_{ri.name}_col"] = collection


def _owner_keys(results: Sequence[Entity]) -> list[Any]:
    from nextorm.database import _get_pk_val  # noqa: PLC0415

    return [key for key in map(_get_pk_val, results) if key is not None]


def _one_to_many(
    database: Any,
    entity_cls: type[Entity],
    ri: RelationInfo,
    target: type[Entity],
    results: Sequence[Entity],
) -> Plan:
    back = back_single(entity_cls, ri, target)
    if back is None:
        return
    loaded: dict[tuple[str, ...], list[Entity]] = {}
    found = yield target, match_any(fk_columns(back, entity_cls), _owner_keys(results))
    for obj in found:
        key = cast("dict[str, object]", vars(obj)).get(f"_{back.name}_id")
        loaded.setdefault(_norm(key), []).append(obj)
    _attach(database, ri, results, loaded)


def _many_to_many(
    database: Any,
    entity_cls: type[Entity],
    ri: RelationInfo,
    target: type[Entity],
    results: Sequence[Entity],
) -> Plan:
    from nextorm.database import _get_pk_val  # noqa: PLC0415

    layout = join_table(entity_cls, ri, target)
    loaded: dict[tuple[str, ...], list[Entity]] = {}
    links: list[tuple[tuple[str, ...], object]] = []
    width = len(layout.owner_columns)
    columns = (*layout.owner_columns, *layout.target_columns)
    rows = yield (
        None,
        Select(
            columns=tuple(ColumnRef(c) for c in columns),
            from_table=layout.name,
            where=match_any(layout.owner_columns, _owner_keys(results)),
        ),
    )
    for row in rows:
        values: tuple[object, ...] = tuple(row[i] for i in range(len(columns)))
        related = values[width:]
        key: object = related[0] if len(related) == 1 else related
        links.append((_norm(values[:width]), key))
    if links:
        wanted = list(dict.fromkeys(key for _, key in links))
        found = yield target, match_any(pk_columns(target), wanted)
        by_key = {_norm(_get_pk_val(obj)): obj for obj in found}
        for owner, key in links:
            # a link may point at a row that no longer exists
            loaded.setdefault(owner, []).extend(filter(None, [by_key.get(_norm(key))]))
    _attach(database, ri, results, loaded)
