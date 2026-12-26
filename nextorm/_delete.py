"""Deleting an entity and cascading to related ones, for sync and async databases."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from nextorm._relations import back_set, back_single, fk_columns, join_table, match
from nextorm.fields import RelationKind
from nextorm.sql.nodes import Delete, Literal, Update

if TYPE_CHECKING:
    from collections.abc import Generator

    from nextorm.entity import Entity

#: ``(table, primary key)`` of an entity whose deletion is under way.
type DeletingKey = tuple[str, object]

#: ``("find", entity_cls, condition)`` asks for the matching entities,
#: ``("run", statement, None)`` executes a statement and
#: ``("delete", entity, None)`` deletes another entity with the same cascade.
type Request = tuple[str, Any, Any]


def delete_plan(
    database: Any, entity: Entity, deleting: set[DeletingKey]
) -> Generator[Request, Any, None]:
    """Delete *entity*, yielding the database work to do.

    *deleting* holds the entities higher up in the cascade, which data referring
    in a circle would otherwise delete again and again.
    """
    from nextorm.database import _build_pk_where, _get_pk_val  # noqa: PLC0415
    from nextorm.entity import _resolve_entity_target  # noqa: PLC0415
    from nextorm.session import _get_session_stack  # noqa: PLC0415

    entity_cls = type(entity)
    database._require_mapped(entity_cls)
    pk_val = _get_pk_val(entity)
    pk_fields = entity_cls._pk_fields_
    if not pk_fields:
        raise RuntimeError(f"Entity {entity_cls.__name__!r} has no primary-key field.")
    if pk_val is None:
        raise ValueError(
            f"Cannot delete {entity_cls.__name__!r}: primary key is None (entity has not been saved)."
        )
    table = database._schema[entity_cls._table_name_]
    deleting.add((table.name, pk_val))

    for ri in entity_cls._relations_.values():
        target_cls = _resolve_entity_target(ri.spec.target)
        if target_cls is None or target_cls._table_name_ not in database._schema:
            continue  # not mapped to this database

        if ri.spec.kind == RelationKind.SINGLE:
            # A one-to-one whose key is on the target, deleted when asked for
            if not ri.spec.cascade_delete or ri.spec.reverse is None:
                continue
            if set(fk_columns(ri, target_cls)) <= set(table.column_names()):
                continue  # the key is here: the target stays
            back = target_cls._relations_.get(ri.spec.reverse)
            if back is None or back.spec.kind != RelationKind.SINGLE:
                continue
            found = yield "find", target_cls, match(fk_columns(back, entity_cls), pk_val)
            children = found[:1]
        elif back_set(entity_cls, ri, target_cls) is not None:
            # Many-to-many: delete the links of this entity
            layout = join_table(entity_cls, ri, target_cls)
            where = match(layout.owner_columns, pk_val)
            yield "run", Delete(table=layout.name, where=where), None
            continue
        else:
            back = back_single(entity_cls, ri, target_cls)
            if back is None:
                continue  # pragma: no cover — a Set without a reverse reference
            columns = fk_columns(back, entity_cls)
            cascade = back.spec.cascade_delete
            if cascade is None:
                cascade = not back.spec.nullable
            if not cascade:
                update = Update(
                    table=target_cls._table_name_,
                    assignments=tuple((column, Literal(None)) for column in columns),
                    where=match(columns, pk_val),
                )
                yield "run", update, None
                continue
            children = yield "find", target_cls, match(columns, pk_val)

        for child in cast("list[Entity]", children):
            if (type(child)._table_name_, _get_pk_val(child)) not in deleting:
                yield "delete", child, None

    entity.before_delete()
    yield "run", Delete(table=table.name, where=_build_pk_where(entity_cls, pk_val)), None
    # Clear all PK fields
    for fname in pk_fields:
        if fname in entity_cls._fields_:
            setattr(entity, fname, None)
        else:
            vars(entity).pop(f"_{fname}_id", None)
    entity.after_delete()

    # Clearing the key marked the entity as changed: a session must not write it
    cache = _get_session_stack().current
    if cache is not None:
        cache.remove(entity, pk_val)
        cache.unschedule_save(entity)
