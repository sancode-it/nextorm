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

if TYPE_CHECKING:
    from nextorm.database import Database
    from nextorm.entity import Entity, RelationInfo
    from nextorm.query import QuerySet

__all__ = ["RelatedCollection"]


def _save_new(db: Database, entity: Entity, seen: set[int] | None = None) -> None:
    """Insert *entity* unless it is stored already, after the new ones it refers to."""
    from nextorm.entity import Entity as _Entity  # noqa: PLC0415

    seen = set() if seen is None else seen
    if "_dbvals_" in vars(entity) or id(entity) in seen:
        return
    seen.add(id(entity))
    for name, ri in type(entity)._relations_.items():
        related: object = vars(entity).get(f"_{name}_obj")
        if ri.spec.kind == RelationKind.SINGLE and isinstance(related, _Entity):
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

    def _require_writable_db(self) -> Database:
        """Return the database for a change, which has to be a synchronous one."""
        db = self._require_db()
        if inspect.iscoroutinefunction(db._execute_dml):
            raise TypeError(
                f"Cannot change related collection '{self._ri.name}' of an AsyncDatabase: "
                "this is not supported yet. For one-to-many, set the reference on the "
                "related entity and save it with asave()."
            )
        return db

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
        """Return a :class:`~nextorm.query.QuerySet` scoped to this collection."""
        db = self._require_db()
        target_cls = self._resolve_target()
        qs: QuerySet[ET] = db.select(target_cls)  # type: ignore[arg-type]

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
            if self._owner_pk() is None:
                return []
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
        target_cls = self._resolve_target()
        if not isinstance(item, target_cls):
            return False
        from nextorm.database import _get_pk_val  # noqa: PLC0415

        pk = _get_pk_val(item)
        if pk is None:
            return False

        if self._is_m2m():
            layout = self._join_table()
            db = self._require_db()

            from nextorm.sql.nodes import BinOp, Select, Star  # noqa: PLC0415

            stmt = Select(
                columns=(Star(),),
                from_table=layout.name,
                where=BinOp(
                    match(layout.owner_columns, self._owner_pk()),
                    "AND",
                    match(layout.target_columns, pk),
                ),
                limit=1,
            )
            assert db._builder is not None
            sql, params = db._builder.render(stmt)
            return bool(db._execute(sql, params))

        # Check whether the FK on target points to our owner
        back_ref = self._back_ref()
        if back_ref is None:
            return False
        stored = item.__dict__.get(f"_{back_ref.name}_id")
        if stored is None:
            stored = item.__dict__.get(f"_{back_ref.name}_obj")
        if stored is None:
            return False
        from nextorm.entity import Entity as _Entity  # noqa: PLC0415

        if isinstance(stored, _Entity):
            stored = _get_pk_val(stored)
        return bool(stored == self._owner_pk())

    # ------------------------------------------------------------------
    # Query methods
    # ------------------------------------------------------------------

    def count(self) -> int:
        """Return the number of items without loading them."""
        if self._owner_pk() is None:
            return 0
        return self._build_queryset().count()

    def is_empty(self) -> bool:
        """Return ``True`` if the collection has no items."""
        return not self._build_queryset().exists()

    def copy(self) -> set[ET]:
        """Return a plain Python ``set`` of all loaded items."""
        return set(self._ensure_loaded())

    def load(self) -> list[ET]:
        """Eagerly load all items and return them as a list."""
        return self._ensure_loaded()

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
        # Flatten items: accept both individual args and iterables
        flat_items: list[ET] = []
        for item in items:
            if isinstance(item, (list, tuple)):
                flat_items.extend(cast("Iterable[ET]", item))
            else:
                flat_items.append(cast("ET", item))

        db = self._require_writable_db()
        _save_new(db, self._owner)
        if self._is_m2m():
            for item in flat_items:
                _save_new(db, item)
        owner_pk = self._owner_pk()

        if self._is_m2m():
            layout = self._join_table()

            from nextorm.database import _get_pk_val as _gpv  # noqa: PLC0415
            from nextorm.sql.nodes import Insert, Param  # noqa: PLC0415

            assert db._builder is not None
            for item in flat_items:
                values = (*key_values(owner_pk), *key_values(_gpv(item)))
                stmt = Insert(
                    table=layout.name,
                    columns=(*layout.owner_columns, *layout.target_columns),
                    values=tuple(Param(value=v) for v in values),
                )
                sql, params = db._builder.render(stmt)
                db._execute_dml(sql, params)
        else:
            back_ref = self._back_ref()
            if back_ref is None:
                raise RuntimeError(f"Cannot add to {self._ri.name}: no Single back-reference found.")
            for item in flat_items:
                setattr(item, back_ref.name, self._owner)
                if "_dbvals_" in vars(item):
                    db.save(item)
                else:
                    _save_new(db, item)

        self._invalidate()

    def remove(self, *items: ET | Iterable[ET]) -> None:
        """Remove one or more items from this collection.

        Accepts either individual items or an iterable of items::

            collection.remove(item1, item2)  # Individual items
            collection.remove([item1, item2])  # List or other iterable of items

        For M2M: deletes rows from the join table.
        For O2M: sets the FK column to NULL (requires nullable FK).
        """
        # Flatten items: accept both individual args and iterables
        flat_items: list[ET] = []
        for item in items:
            if isinstance(item, (list, tuple)):
                flat_items.extend(cast("Iterable[ET]", item))
            else:
                flat_items.append(cast("ET", item))

        db = self._require_writable_db()
        owner_pk = self._owner_pk()

        if self._is_m2m():
            layout = self._join_table()

            from nextorm.database import _get_pk_val as _gpv  # noqa: PLC0415
            from nextorm.sql.nodes import BinOp, Delete  # noqa: PLC0415

            assert db._builder is not None
            for item in flat_items:
                stmt = Delete(
                    table=layout.name,
                    where=BinOp(
                        match(layout.owner_columns, owner_pk),
                        "AND",
                        match(layout.target_columns, _gpv(item)),
                    ),
                )
                sql, params = db._builder.render(stmt)
                db._execute_dml(sql, params)
        else:
            # Find any Single back-reference (nullable or not) on the target
            back_ref = self._back_ref()
            if back_ref is None:
                raise RuntimeError(
                    f"Cannot remove from {self._ri.name}: no Single "
                    "back-reference found on the target entity."
                )
            for item in flat_items:
                if back_ref.spec.nullable:
                    # Nullable FK: set to NULL
                    setattr(item, back_ref.name, None)
                    db.save(item)
                else:
                    # Required FK: item cannot exist without owner — delete it
                    db.delete_instance(item)

        self._invalidate()

    def clear(self) -> None:
        """Remove all items from this collection."""
        db = self._require_writable_db()
        owner_pk = self._owner_pk()

        if self._is_m2m():
            layout = self._join_table()
            from nextorm.sql.nodes import Delete  # noqa: PLC0415

            assert db._builder is not None
            stmt = Delete(table=layout.name, where=match(layout.owner_columns, owner_pk))
            sql, params = db._builder.render(stmt)
            db._execute_dml(sql, params)
        else:
            target_cls = self._resolve_target()
            back_ref = self._back_ref()
            if back_ref is None or not back_ref.spec.nullable:
                raise RuntimeError(
                    f"Cannot clear {self._ri.name}: no nullable Single "
                    "back-reference found. Declare Single[...| None] on the target."
                )
            columns = fk_columns(back_ref, type(self._owner))
            from nextorm.sql.nodes import Literal, Update  # noqa: PLC0415

            assert db._builder is not None
            stmt_u = Update(
                table=target_cls._table_name_,
                assignments=tuple((column, Literal(None)) for column in columns),
                where=match(columns, owner_pk),
            )
            sql, params = db._builder.render(stmt_u)
            db._execute_dml(sql, params)

        self._invalidate()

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
        if not self._is_m2m():
            raise RuntimeError(
                f"drop_table() is only valid for many-to-many relations. "
                f"Relation {self._ri.name} is one-to-many. "
                f"Use {self._resolve_target().__name__}.drop_table() instead."
            )
        db = self._require_writable_db()
        db.drop_table(self._join_table().name, if_exists=True, with_all_data=with_all_data)

    def create(self, **kwargs: Any) -> ET:
        """Create a related entity and immediately link it to this collection.

        The entity is saved to the database first (to obtain a primary key),
        then linked via :meth:`add`.  Returns the newly created entity.
        """
        db = self._require_db()
        target_cls = self._resolve_target()
        item: ET = cast("ET", target_cls(**kwargs))
        # Save the item first so it gets a primary key (required for M2M join inserts
        # and for O2M where add() will UPDATE the FK column).
        db.save(item)
        self.add(item)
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
