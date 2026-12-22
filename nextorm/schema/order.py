"""Foreign-key dependency ordering of tables."""

from __future__ import annotations

from nextorm.schema.core import ForeignKey, Table

__all__ = ["sort_tables"]


def sort_tables(tables: list[Table]) -> tuple[list[Table], list[tuple[str, ForeignKey]]]:
    """Sort *tables* so that every table follows the tables it references.

    Returns ``(ordered, cyclic)``.  *cyclic* lists the ``(table_name,
    foreign_key)`` pairs that close a reference cycle, so their referenced table
    cannot come first.  Self-references and references to tables outside
    *tables* impose no order.  Unrelated tables keep their relative order.
    """
    by_name = {table.name: table for table in tables}
    ordered: list[Table] = []
    cyclic: list[tuple[str, ForeignKey]] = []
    done: set[str] = set()
    visiting: set[str] = set()

    def visit(table: Table) -> None:
        visiting.add(table.name)
        for fk in table.foreign_keys:
            ref = by_name.get(fk.ref_table)
            if ref is None or ref is table or ref.name in done:
                continue
            if ref.name in visiting:
                cyclic.append((table.name, fk))
            else:
                visit(ref)
        visiting.remove(table.name)
        done.add(table.name)
        ordered.append(table)

    for table in tables:
        if table.name not in done:
            visit(table)
    return ordered, cyclic
