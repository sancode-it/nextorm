"""RelatedCollection — lazy collection returned by ``Set[T]`` relation access.

Usage::

    post = db.select(Post).fetch_one()
    post.comments  # → RelatedCollection[Comment]
    post.comments.count()  # → int (SELECT COUNT(*))
    for c in post.comments:
        print(c.text)  # lazy-loads all comments on first iteration

    post.comments.add(Comment(text="hello"))
    post.comments.remove(comment)
    post.comments.clear()
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable, Iterator  # noqa: TC003
from typing import TYPE_CHECKING, Any, cast

from nextorm._relations import (
    JoinTable,
    back_set,
    back_single,
    fk_columns,
    join_on,
    join_table,
    key_values,
    match,
    pk_columns,
)
from nextorm.fields import RelationKind
from nextorm.sql.nodes import BinOp, Delete, Insert, Literal, Param, Select, Star, Update

if TYPE_CHECKING:
    from nextorm.async_database import AsyncDatabase
    from nextorm.database import Database
    from nextorm.entity import Entity, RelationInfo
    from nextorm.query import QuerySet

__all__ = ["RelatedCollection"]


def _key_of(entity: object) -> Any:
    """Return the primary-key value of *entity*."""
    from nextorm.database import _get_pk_val  # noqa: PLC0415

    return _get_pk_val(cast("Entity", entity))


def _flatten[ET: Entity](items: tuple[ET | Iterable[ET], ...]) -> list[ET]:
    """Accept both individual items and lists or tuples of items."""
    flat: list[ET] = []
    for item in items:
        if isinstance(item, (list, tuple)):
            flat.extend(cast("Iterable[ET]", item))
        else:
            flat.append(cast("ET", item))
    return flat


async def _asave_new(db: AsyncDatabase, entity: Entity, seen: set[int] | None = None) -> None:
    """Async counterpart of :func:`_save_new`."""
    seen = set() if seen is None else seen
    if "_dbvals_" in vars(entity) or id(entity) in seen:
        return
    seen.add(id(entity))
    for name, related in _referred(entity):
        await _asave_new(db, related, seen)
        setattr(entity, name, related)  # its key may only exist now
    # Unlike with _save_new(), no synchronous lifecycle hook can have saved it
    await db.asave(entity)


def _referred(entity: Entity) -> list[tuple[str, Entity]]:
    """Return the entities assigned to the to-one relations of *entity*."""
    from nextorm.entity import Entity as _Entity  # noqa: PLC0415

    found: list[tuple[str, Entity]] = []
    for name, ri in type(entity)._relations_.items():
        related: object = vars(entity).get(f"_{name}_obj")
        if ri.spec.kind == RelationKind.SINGLE and isinstance(related, _Entity):
            found.append((name, related))
    return found


def _save_new(db: Database, entity: Entity, seen: set[int] | None = None) -> None:
    """Insert *entity* unless it is stored already, after the new ones it refers to."""
    seen = set() if seen is None else seen
    if "_dbvals_" in vars(entity) or id(entity) in seen:
        return
    seen.add(id(entity))
    for name, related in _referred(entity):
        _save_new(db, related, seen)
        if "_dbvals_" not in vars(entity):
            setattr(entity, name, related)  # its key may only exist now
    if "_dbvals_" not in vars(entity):  # a lifecycle hook may have saved it
        db.save(entity)


class RelatedCollection[ET: Entity]:
    """A lazy, database-backed collection representing one side of a relation.

    Instances are created by :class:`~nextorm.entity.SetDescriptor` on
    first attribute access.  They hold a weak logical reference to the owner
    entity so that individual collections can be GC'd when not needed.

    The collection is *not* thread-safe.  Use separate collection objects in
    separate threads.

    Parameters
    ----------
    owner:
        The entity instance that owns this relation attribute.
    ri:
        The :class:`~nextorm.entity.RelationInfo` for this relation.
    db:
        The :class:`~nextorm.database.Database` to query.  ``None`` when the
        owner entity was not loaded from a database (e.g. a freshly created
        but unsaved entity).

    """

    def __init__(
        self,
        owner: Entity,
        ri: RelationInfo,
        db: Database | None,
    ) -> None:
        self._owner = owner
        self._ri = ri
        self._db = db
        self._cache: list[ET] | None = None

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _require_db(self) -> Database:
        if self._db is None:
            raise RuntimeError(
                f"Cannot access related collection '{self._ri.name}': "
                "the owner entity has no database context. "
                "Load it via db.select(...).fetch_all() first."
            )
        return self._db

    def _is_async(self) -> bool:
        return inspect.iscoroutinefunction(getattr(self._db, "_execute_dml", None))

    def _require_sync_db(self, instead: str) -> Database:
        """Return the database, rejecting an async one in favour of *instead*."""
        db = self._require_db()
        if self._is_async():
            raise TypeError(
                f"Related collection '{self._ri.name}' belongs to an AsyncDatabase: "
                f"use 'await ....{instead}' instead."
            )
        return db

    def _require_async_db(self, instead: str) -> AsyncDatabase:
        """Return the database, rejecting a sync one in favour of *instead*."""
        db = self._require_db()
        if not self._is_async():
            raise TypeError(
                f"Related collection '{self._ri.name}' belongs to a Database: "
                f"use '{instead}' instead."
            )
        return cast("AsyncDatabase", db)

    def _has_key(self) -> bool:
        """Tell whether the owner has a complete primary key, so can have relations."""
        pk = self._owner_pk()
        return pk is not None and None not in key_values(pk)

    def _owner_pk(self) -> Any:
        from nextorm.database import _get_pk_val  # noqa: PLC0415

        return _get_pk_val(self._owner)

    def _resolve_target(self) -> type[Entity]:
        """Return the concrete target entity class."""
        from nextorm.entity import _resolve_entity_target  # noqa: PLC0415

        target = self._ri.spec.target
        resolved = _resolve_entity_target(target)
        if resolved is None:
            tname = target if isinstance(target, str) else repr(target)
            raise RuntimeError(
                f"Cannot resolve forward-reference target '{tname}'. "
                "Ensure the entity is defined and registered."
            )
        return resolved

    def _is_m2m(self) -> bool:
        """Return True when the relation is many-to-many (join table exists).

        A relation is M2M when both sides carry a Set pointing at each other.
        When ``reverse`` is declared we check only that specific back-reference
        to avoid false positives when the target entity happens to have another
        unrelated Set pointing at the owner (e.g. User has both Set[Shop]
        via 'owner' and Set[Shop] via 'followers').
        """
        return back_set(type(self._owner), self._ri, self._resolve_target()) is not None

    def _join_table(self) -> JoinTable:
        return join_table(type(self._owner), self._ri, self._resolve_target())

    def _back_ref(self) -> RelationInfo | None:
        """Return the ``Single`` on the target behind a one-to-many collection."""
        return back_single(type(self._owner), self._ri, self._resolve_target())

    def _build_queryset(self) -> QuerySet[ET]:
        """Return a query set scoped to this collection.

        With an ``AsyncDatabase`` it is an
        :class:`~nextorm.async_database.AsyncQuerySet`, which has the same
        methods to narrow it and awaitable ones to run it.
        """
        db = self._require_db()
        target_cls = self._resolve_target()
        select: Any = cast("AsyncDatabase", db).aselect if self._is_async() else db.select
        qs: QuerySet[ET] = select(target_cls)
        if not self._has_key():
            # "= NULL" would match the rows that refer to nothing
            return qs.filter(BinOp(Literal(1), "=", Literal(0)))

        if self._is_m2m():
            # SELECT target.* FROM target JOIN <join> ON target.<pk> = <join>.<target>
            # WHERE <join>.<owner> = <pk>
            layout = self._join_table()
            join_cond = join_on(
                pk_columns(target_cls),
                target_cls._table_name_,
                layout.target_columns,
                layout.name,
            )
            owner_cond = match(layout.owner_columns, self._owner_pk(), layout.name)
            return qs.join(layout.name, join_cond).filter(owner_cond)

        # O2M — filter by FK column(s) on target side
        owner_cls = type(self._owner)
        back_ref = self._back_ref()
        if back_ref is None:
            raise RuntimeError(
                f"Cannot find Single back-reference on "
                f"{target_cls.__name__} pointing at {owner_cls.__name__}. "
                "Ensure a Single[...] attribute is declared on the target."
            )
        return qs.filter(match(fk_columns(back_ref, owner_cls), self._owner_pk()))

    def _ensure_loaded(self) -> list[ET]:
        """Load all items into the cache and return it."""
        if self._cache is None:
            if not self._has_key():
                return []
            self._require_sync_db("aload()")
            self._cache = self._build_queryset().fetch_all()
        return self._cache

    def _invalidate(self) -> None:
        """Invalidate the in-memory cache so the next access re-queries."""
        self._cache = None

    # ------------------------------------------------------------------
    # Sequence-like interface
    # ------------------------------------------------------------------

    def __iter__(self) -> Iterator[ET]:
        """Iterate over all related objects, loading them from the database if necessary."""
        yield from self._ensure_loaded()

    def __len__(self) -> int:
        """Return the number of related objects via ``SELECT COUNT(*)``."""
        return self.count() if self._cache is None else len(self._cache)

    def __contains__(self, item: object) -> bool:
        if not isinstance(item, self._resolve_target()):
            return False
        pk = _key_of(item)
        if pk is None or not self._has_key():
            return False
        if self._is_async():
            if self._cache is not None:
                return any(_key_of(loaded) == pk for loaded in self._cache)
            self._require_sync_db("acontains()")

        if self._is_m2m():
            db = self._require_db()
            assert db._builder is not None
            sql, params = db._builder.render(self._link_exists(pk))
            return bool(db._execute(sql, params))

        # Check whether the FK on target points to our owner
        back_ref = self._back_ref()
        if back_ref is None:
            return False
        stored = vars(item).get(f"_{back_ref.name}_id")
        if stored is None:
            stored = vars(item).get(f"_{back_ref.name}_obj")
        if stored is None:
            return False
        from nextorm.entity import Entity as _Entity  # noqa: PLC0415

        if isinstance(stored, _Entity):
            stored = _key_of(stored)
        return bool(stored == self._owner_pk())

    async def acontains(self, item: object) -> bool:
        """Async counterpart of ``item in collection``."""
        db = self._require_async_db("item in collection")
        if not isinstance(item, self._resolve_target()):
            return False
        pk = _key_of(item)
        if pk is None or not self._has_key():
            return False
        if self._is_m2m():
            assert db._builder is not None
            sql, params = db._builder.render(self._link_exists(pk))
            return bool(await db._execute(sql, params))
        # Ask the database, as the item may have changed since it was loaded
        from nextorm._relations import match as _match  # noqa: PLC0415

        columns = pk_columns(self._resolve_target())
        query: Any = self._build_queryset().filter(_match(columns, pk, type(item)._table_name_))
        return bool(await query.exists())

    # ------------------------------------------------------------------
    # Query methods
    # ------------------------------------------------------------------

    def count(self) -> int:
        """Return the number of items without loading them."""
        if not self._has_key():
            return 0
        self._require_sync_db("acount()")
        return self._build_queryset().count()

    async def acount(self) -> int:
        """Async counterpart of :meth:`count`."""
        self._require_async_db("count()")
        if not self._has_key():
            return 0
        query: Any = self._build_queryset()
        return cast("int", await query.count())

    def is_empty(self) -> bool:
        """Return ``True`` if the collection has no items."""
        self._require_sync_db("ais_empty()")
        return not self._build_queryset().exists()

    async def ais_empty(self) -> bool:
        """Async counterpart of :meth:`is_empty`."""
        self._require_async_db("is_empty()")
        query: Any = self._build_queryset()
        return not await query.exists()

    def copy(self) -> set[ET]:
        """Return a plain Python ``set`` of all loaded items."""
        return set(self._ensure_loaded())

    def load(self) -> list[ET]:
        """Eagerly load all items and return them as a list."""
        return self._ensure_loaded()

    async def aload(self) -> list[ET]:
        """Async counterpart of :meth:`load`.

        Afterwards the collection can be iterated, and ``len()`` and ``in`` work.
        """
        self._require_async_db("load()")
        if self._cache is None:
            if not self._has_key():
                return []
            query: Any = self._build_queryset()
            self._cache = cast("list[ET]", await query.fetch_all())
        return self._cache

    def filter(self, *conditions: Any, **kwargs: Any) -> QuerySet[ET]:
        """Return a filtered :class:`~nextorm.query.QuerySet` for this collection.

        Accepts :class:`~nextorm.sql.nodes.SqlNode` conditions and keyword
        equality shortcuts.  For lambda predicates use :meth:`where` instead:

        .. code-block:: python

            post.comments.filter(Comment.approved == True)
            post.comments.filter(approved=True)
            post.comments.filter(Comment.score > 5, approved=True)
        """
        qs = self._build_queryset()
        for cond in conditions:
            qs = qs.filter(cond)
        return qs.filter(**kwargs)

    def where(self, predicate: Callable[[Any], Any]) -> QuerySet[ET]:
        """Narrow results using a lambda predicate over a column proxy.

        The lambda receives a proxy whose attribute accesses return
        :class:`~nextorm.expr.ColumnExpr` objects, so comparison operators
        build SQL conditions transparently.  M2M containment and boolean
        attribute checks are also supported via bytecode decompilation:

        .. code-block:: python

            post.comments.where(lambda c: c.approved == True)
            post.comments.where(lambda c: c.score > 5)
        """
        from nextorm.generators import _apply_predicate  # noqa: PLC0415

        qs = self._build_queryset()
        target_cls = self._resolve_target()
        return _apply_predicate(qs, predicate, target_cls)  # type: ignore[no-any-return]

    def select(
        self,
        predicate: Callable[[Any], Any] | None = None,
        /,
        *conditions: Any,
        **kwargs: Any,
    ) -> QuerySet[ET]:
        """Return a :class:`~nextorm.query.QuerySet` for this collection.

        Accepts the same optional arguments as :meth:`~nextorm.entity.Entity.select`:
        an optional lambda *predicate*, positional :class:`~nextorm.sql.nodes.SqlNode`
        *conditions*, and keyword equality *kwargs* — all combined with ``AND``:

        .. code-block:: python

            # Whole collection (no filter)
            post.comments.select()

            # Lambda predicate
            post.comments.select(lambda c: c.approved == True)

            # SqlNode conditions
            post.comments.select(Comment.approved == True)

            # Keyword equality shortcuts
            post.comments.select(approved=True)

            # All combined
            post.comments.select(lambda c: c.score > 5, Comment.approved == True, spam=False)
        """
        qs = self._build_queryset()
        if predicate is not None:
            from nextorm.generators import _apply_predicate  # noqa: PLC0415

            target_cls = self._resolve_target()
            qs = _apply_predicate(qs, predicate, target_cls)
        for cond in conditions:
            qs = qs.filter(cond)
        return qs.filter(**kwargs)

    def order_by(self, *items: Any) -> QuerySet[ET]:
        """Return an ordered :class:`~nextorm.query.QuerySet` for this collection."""
        return self._build_queryset().order_by(*items)

    def page(self, pagenum: int, pagesize: int = 10) -> QuerySet[ET]:
        """Return a page of this collection's items (1-based page numbers)."""
        return self._build_queryset().page(pagenum, pagesize)

    def random(self, n: int) -> QuerySet[ET]:
        """Return *n* randomly selected items from this collection."""
        return self._build_queryset().random(n)

    # ------------------------------------------------------------------
    # Mutation methods
    # ------------------------------------------------------------------

    def add(self, *items: ET | Iterable[ET]) -> None:
        """Add one or more items to this collection.

        Accepts either individual items or an iterable of items::

            collection.add(item1, item2)  # Individual items
            collection.add([item1, item2])  # List or other iterable of items

        For M2M: inserts rows into the join table.
        For O2M: updates the FK column on each item.

        The owner and the items need not be saved yet: they are inserted first,
        together with any new entity they refer to.
        """
        flat_items = _flatten(items)
        db = self._require_sync_db("aadd()")
        _save_new(db, self._owner)
        if self._is_m2m():
            for item in flat_items:
                _save_new(db, item)
            for sql, params in self._link_statements(flat_items):
                db._execute_dml(sql, params)
        else:
            back_ref = self._back_ref_to("add to")
            for item in flat_items:
                setattr(item, back_ref.name, self._owner)
                if "_dbvals_" in vars(item):
                    db.save(item)
                else:
                    _save_new(db, item)

        self._invalidate()

    async def aadd(self, *items: ET | Iterable[ET]) -> None:
        """Async counterpart of :meth:`add`."""
        flat_items = _flatten(items)
        db = self._require_async_db("add()")
        await _asave_new(db, self._owner)
        if self._is_m2m():
            for item in flat_items:
                await _asave_new(db, item)
            for sql, params in self._link_statements(flat_items):
                await db._execute_dml(sql, params)
        else:
            back_ref = self._back_ref_to("add to")
            for item in flat_items:
                setattr(item, back_ref.name, self._owner)
                if "_dbvals_" in vars(item):
                    await db.asave(item)
                else:
                    await _asave_new(db, item)

        self._invalidate()

    def remove(self, *items: ET | Iterable[ET]) -> None:
        """Remove one or more items from this collection.

        Accepts either individual items or an iterable of items::

            collection.remove(item1, item2)  # Individual items
            collection.remove([item1, item2])  # List or other iterable of items

        For M2M: deletes rows from the join table.
        For O2M: sets an optional reference to NULL, and deletes an item whose
        reference is required.
        """
        flat_items = _flatten(items)
        db = self._require_sync_db("aremove()")
        if not self._has_key():
            return  # an unsaved owner has nothing to remove
        if self._is_m2m():
            for sql, params in self._unlink_statements(flat_items):
                db._execute_dml(sql, params)
        else:
            back_ref = self._back_ref_to("remove from")
            for item in flat_items:
                if back_ref.spec.nullable:
                    setattr(item, back_ref.name, None)
                    db.save(item)
                else:
                    # Required FK: item cannot exist without owner — delete it
                    db.delete_instance(item)

        self._invalidate()

    async def aremove(self, *items: ET | Iterable[ET]) -> None:
        """Async counterpart of :meth:`remove`.

        An item with a required reference is deleted by
        :meth:`~nextorm.async_database.AsyncDatabase.adelete_instance`.
        """
        flat_items = _flatten(items)
        db = self._require_async_db("remove()")
        if not self._has_key():
            return
        if self._is_m2m():
            for sql, params in self._unlink_statements(flat_items):
                await db._execute_dml(sql, params)
        else:
            back_ref = self._back_ref_to("remove from")
            for item in flat_items:
                if back_ref.spec.nullable:
                    setattr(item, back_ref.name, None)
                    await db.asave(item)
                else:
                    await db.adelete_instance(item)

        self._invalidate()

    def clear(self) -> None:
        """Remove all items from this collection."""
        db = self._require_sync_db("aclear()")
        if self._has_key():
            db._execute_dml(*self._clear_statement())
        self._invalidate()

    async def aclear(self) -> None:
        """Async counterpart of :meth:`clear`."""
        db = self._require_async_db("clear()")
        if self._has_key():
            await db._execute_dml(*self._clear_statement())
        self._invalidate()

    # ------------------------------------------------------------------
    # Statements shared by the sync and async methods
    # ------------------------------------------------------------------

    def _back_ref_to(self, action: str) -> RelationInfo:
        back_ref = self._back_ref()
        if back_ref is None:
            raise RuntimeError(
                f"Cannot {action} {self._ri.name}: no Single back-reference found "
                "on the target entity."
            )
        return back_ref

    def _link_exists(self, pk: object) -> Select:
        layout = self._join_table()
        return Select(
            columns=(Star(),),
            from_table=layout.name,
            where=BinOp(
                match(layout.owner_columns, self._owner_pk()),
                "AND",
                match(layout.target_columns, pk),
            ),
            limit=1,
        )

    def _link_statements(self, items: list[ET]) -> list[tuple[str, list[Any]]]:
        layout = self._join_table()
        builder = self._require_db()._builder
        assert builder is not None
        owner = key_values(self._owner_pk())
        return [
            builder.render(
                Insert(
                    table=layout.name,
                    columns=(*layout.owner_columns, *layout.target_columns),
                    values=tuple(Param(value=v) for v in (*owner, *key_values(_key_of(item)))),
                )
            )
            for item in items
        ]

    def _unlink_statements(self, items: list[ET]) -> list[tuple[str, list[Any]]]:
        layout = self._join_table()
        builder = self._require_db()._builder
        assert builder is not None
        owner = match(layout.owner_columns, self._owner_pk())
        return [
            builder.render(
                Delete(
                    table=layout.name,
                    where=BinOp(owner, "AND", match(layout.target_columns, _key_of(item))),
                )
            )
            for item in items
        ]

    def _clear_statement(self) -> tuple[str, list[Any]]:
        builder = self._require_db()._builder
        assert builder is not None
        owner_pk = self._owner_pk()
        if self._is_m2m():
            layout = self._join_table()
            where = match(layout.owner_columns, owner_pk)
            return builder.render(Delete(table=layout.name, where=where))
        back_ref = self._back_ref()
        if back_ref is None or not back_ref.spec.nullable:
            raise RuntimeError(
                f"Cannot clear {self._ri.name}: no nullable Single "
                "back-reference found. Declare Single[...| None] on the target."
            )
        columns = fk_columns(back_ref, type(self._owner))
        return builder.render(
            Update(
                table=self._resolve_target()._table_name_,
                assignments=tuple((column, Literal(None)) for column in columns),
                where=match(columns, owner_pk),
            )
        )

    def drop_table(self, *, with_all_data: bool = False) -> None:
        """Drop the join table associated with this M2M collection.

        Only valid for many-to-many relations. For one-to-many relations, use
        the target entity's :meth:`~nextorm.entity.Entity.drop_table` method instead.

        Parameters
        ----------
        with_all_data:
            When ``False``, raises an error if the join table contains data.
            When ``True``, drops the table regardless of content.

        Raises :exc:`RuntimeError` if the relation is not M2M or if the join table
        contains data and ``with_all_data`` is ``False``.

        Example::

            # For a many-to-many relation like: items = Set[OrderItem](...)
            order.items.drop_table(with_all_data=True)
        """
        db = self._require_sync_db("adrop_table()")
        self._require_join_table()
        db.drop_table(self._join_table().name, if_exists=True, with_all_data=with_all_data)

    async def adrop_table(self, *, with_all_data: bool = False) -> None:
        """Async counterpart of :meth:`drop_table`."""
        db = self._require_async_db("drop_table()")
        self._require_join_table()
        await db.drop_table(self._join_table().name, if_exists=True, with_all_data=with_all_data)

    def _require_join_table(self) -> None:
        if not self._is_m2m():
            raise RuntimeError(
                f"drop_table() is only valid for many-to-many relations. "
                f"Relation {self._ri.name} is one-to-many. "
                f"Use {self._resolve_target().__name__}.drop_table() instead."
            )

    def create(self, **kwargs: Any) -> ET:
        """Create a related entity, save it and link it to this collection.

        Takes the attributes of the new entity, without the reference back to
        the owner of this collection.
        """
        self._require_sync_db("acreate()")
        item: ET = cast("ET", self._resolve_target()(**kwargs))
        self.add(item)  # saves it, after setting the reference to the owner
        return item

    async def acreate(self, **kwargs: Any) -> ET:
        """Async counterpart of :meth:`create`."""
        self._require_async_db("create()")
        item: ET = cast("ET", self._resolve_target()(**kwargs))
        await self.aadd(item)
        return item

    # ------------------------------------------------------------------
    # Repr
    # ------------------------------------------------------------------

    def __repr__(self) -> str:
        from nextorm.entity import _target_name  # noqa: PLC0415

        target = self._ri.spec.target
        target_label = _target_name(target) or repr(target)
        owner_repr = repr(self._owner)
        return f"RelatedCollection[{target_label}]({owner_repr}.{self._ri.name})"
