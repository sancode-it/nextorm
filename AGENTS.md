# Agent Instructions for NextORM

NextORM is a modern Python ORM with async support, full type annotations, and a
PonyORM-inspired query DSL. Minimum Python version: **3.12** (tested on 3.12–3.15 and PyPy3.12).

Fields are declared with an annotation and a marker call (`name: Req[str] = Req(...)`; likewise
`Opt(...)`, `Single(...)`, `Set(...)`, `Local(...)`). `FieldSpec`/`RelationSpec` are for
advanced/internal use only.

---

## Quick-Start Agent Loop

1. **Before editing** — run `pdm test` and `pdm lint` to see the baseline state.
2. **After editing** — run `pdm run fix`, `pdm format`, `pdm typecheck`, `pdm coverage`.
3. **For API changes** — update or add docstrings; update the relevant narrative
   docs under `docs/` (e.g. `docs/relations.rst`, `docs/entities.rst`); rebuild
   docs with `pdm docs-html`.
4. **For any feature/API change** — add an entry to `CHANGELOG.rst` under the
   current unreleased version heading.
5. **Quality gate** — all tests must pass with **100% branch coverage** (Python 3.13+, with the database servers running; see Quality Gates) before work
   is considered complete.

---

## PDM Scripts

| Script | Command | Purpose |
|---|---|---|
| `pdm test` | `pytest` | Run the full test suite |
| `pdm coverage` | `pytest --cov` | Tests + branch coverage report (see `[tool.coverage]` in `pyproject.toml`) |
| `pdm coverage_html` | `pytest --cov --cov-report=html` | Coverage as an HTML report |
| `pdm typecheck` | `pyright`, `mypy`, then `verifytypes` | Run **all** type checkers |
| `pdm pyright` | `pyright` | Pyright only |
| `pdm verifytypes` | `pyright --verifytypes nextorm --ignoreexternal` | Public API type completeness: no errors (missing docstrings are only warnings) |
| `pdm mypy` | `mypy` | mypy only |
| `pdm lint` | `ruff check .` | Ruff linter |
| `pdm fix` | `ruff check --fix .` | Auto-fix linting issues |
| `pdm format` | `ruff format .` | Format code |
| `pdm docs-html` | `sphinx-build -b html docs/ docs/_build/html` | Build Sphinx docs |
| `pdm docs-test` | `sphinx-build -b doctest docs/ docs/_build/doctest` | Run doctests in the docs |
| `pdm docs-clean` | `rm -rf docs/_build` | Remove built docs |

Always run `pdm run fix` and `pdm format` before `pdm typecheck` — the formatter may change lines
that produce spurious type errors when unformatted.

---

## Project Structure

```
nextorm/              Source package
  __init__.py         Public API re-exports (the canonical import surface)
  entity.py           EntityMeta metaclass + Entity base class
  database.py         Sync Database class
  async_database.py   AsyncDatabase + AsyncQuerySet
  query.py            QuerySet (sync)
  fields.py           Field markers: PK, Req, Opt, Set, Single, Local
                      (FieldSpec/RelationSpec for advanced/internal use)
  session.py          db_session context manager / decorator (sync & async)
                      flush/commit/rollback
  collection.py       RelatedCollection (lazy + prefetch collections)
  generators.py       Generator-expression query front-end (select/avg/sum/…)
                      Bytecode decompiler (Python 3.12–3.15 compatible)
  expr.py             ColumnExpr descriptor for column-level query nodes
  _relations.py       Key, foreign-key and join-table columns (DDL and runtime)
  _prefetch.py        Prefetch plan shared by the sync and async query sets
  _delete.py          Cascading delete shared by the sync and async databases
  _boolean.py         Rebuilds and/or/not from bytecode jumps (decompiler)
  sql/                SQL AST nodes + builders (SQLiteBuilder, PostgresBuilder,
                      MariaDBBuilder) and identifier quoting (identifiers.py)
  schema/             DDL renderer + schema introspection
  migrations/         File-based migration runner + CLI
  providers/          Provider abstraction (SyncProvider, AsyncProvider, …)
  pool.py             ConnectionPool / AsyncConnectionPool
  debug.py            set_sql_debug, sql_debugging, capture_sql, async_capture_sql,
                      CapturedQuery, QueryStat, global_stats, clear_global_stats
  exceptions.py       All public exception classes

tests/                One file per feature area
stubs/                Type stubs for third-party packages that lack them
docs/                 Sphinx documentation (Furo theme)
  conf.py             Sphinx config
  *.rst               User-guide chapters
  api/                API reference pages (autodoc)
  _build/html/        Generated HTML (gitignored)
```

---

## Architecture Notes

### Entity registration

`EntityMeta.__new__` adds every `Entity` subclass to a module-level
`_entity_registry` set at class-definition time (i.e. on import).
`Database(entities=[...])` or `db.register(...)` scopes a database to a subset.
`_find_db_for_entity(cls)` walks `_database_registry` to locate the right db.

### Relations and composite keys

A primary key may span several columns, so never assume `<name>_id` or a single
PK field. Take column names and conditions from `_relations.py` (`fk_columns`,
`join_table`, `match`, …); `_pk_field_` is `None` for a composite key. A
composite comparison is a `RowRef` node that the builder expands.

### SQL and dialects

Build statements from `sql/nodes.py` instead of f-strings, so that names are
quoted and placeholders match the driver. Where raw SQL is unavoidable, use the
builder's `_quote_identifier()` and `_param_placeholder()`. Test dialect-related
changes on all three databases (`tests/providers/servers.py`).

### Session / dirty tracking

`db_session` (context manager or decorator) keeps a thread-local + `ContextVar`
stack in `_SessionStack`. Field descriptors record attribute accesses in
`_read_cols_` and mutations in `_dirty_cols_` on the entity instance.
On commit, only changed columns appear in `UPDATE` statements; only accessed
columns are checked by optimistic concurrency.

Statements run in `_statement_scope()` (async: `_astatement_scope()`). Inside a
session it registers the database, so that the session commits or rolls it back.
Outside one, each statement is its own transaction.

### Query compilation

`db.select(Entity)` returns a `QuerySet[Entity]`.  Chained methods (`.filter`,
`.order_by`, `.limit`, …) clone the `QuerySet` without mutating it.  Terminal
methods (`fetch_all`, `get`, `count`, …) compile the accumulated AST nodes
into SQL via the provider-specific `SQLBuilder`.

Generator-expression queries (`select(p for p in Product if p.price > 0)`)
are compiled by bytecode decompilation in `generators.py`.

### Async

`AsyncDatabase.aselect(Entity)` returns `AsyncQuerySet[Entity]`.  Terminal
methods are coroutines (`await qs.fetch_all()`).  Everything else (`.filter`,
`.order_by`, …) is sync — build the query first, `await` only at the terminal.

`Entity.aselect()` and `Entity.aget()` are convenience shortcuts that locate
the `AsyncDatabase` automatically via `_find_db_for_entity`.

### Unified Query API

All entry-point methods share the same calling convention:
`method(predicate=None, *conditions: SqlNode, **kwargs)` — all arguments optional.

| Method | Returns |
|---|---|
| `Entity.select(predicate?, *conditions, **kwargs)` | `QuerySet[Self]` |
| `Entity.aselect(predicate?, *conditions, **kwargs)` | `AsyncQuerySet[Self]` |
| `Entity.get(predicate?, *conditions, **kwargs)` | `Self \| None` |
| `Entity.aget(predicate?, *conditions, **kwargs)` | `Self \| None` |
| `Entity.exists(predicate?, *conditions, **kwargs)` | `bool` |
| `RelatedCollection.select(predicate?, *conditions, **kwargs)` | `QuerySet[T]` |
| `RelatedCollection.where(predicate)` | `QuerySet[T]` |
| `RelatedCollection.filter(*conditions, **kwargs)` | `QuerySet[T]` |
| `QuerySet.where(predicate)` | `QuerySet[ET]` |
| `QuerySet.filter(*conditions, **kwargs)` | `QuerySet[ET]` |
| `AsyncQuerySet.where(predicate)` | `AsyncQuerySet[ET]` |
| `AsyncQuerySet.filter(*conditions, **kwargs)` | `AsyncQuerySet[ET]` |

A keyword naming a to-one relation (`Post.select(author=alice)`) compares its
foreign key column with the entity or primary key value. All keyword handling —
`Entity.select()`/`get()`/`exists()`, `QuerySet.filter()`,
`AsyncQuerySet.filter()` and the `RelatedCollection` methods — goes through
`_kwargs_to_filters()` in `entity.py`; keep sync and async in parity.

### Prefetch / N+1

`QuerySet.prefetch(*relations)` loads each relation in one batch query after the
main SELECT (two for many-to-many: the links, then the entities). Access a relation attribute without
prefetch triggers a per-row lazy SELECT — classic N+1 risk.

### Migrations

`nextorm makemigrations` / `nextorm migrate` / `nextorm showmigrations` are
the CLI entry points (also available as `MigrationRunner` in Python).
Migration files live in a configurable directory; a `_nextorm_migrations` table
tracks applied versions. Creating and dropping tables follows foreign-key order
(`schema/order.py`).

### Field Markers

**Scalar markers:**
- `Req[T]` — required field; supports a positional arg: `name: Req[str] = Req(max_len)`, `Req(size)` for `int`
- `Opt[T]` — optional field (nullable); same positional args as `Req[T]`
  - **Special behavior:** `Opt[str]` and `Opt[LongStr]` store as empty strings by default; only `nullable=True` allows NULL
  - **All other `Opt[T]`** are nullable (allow NULL) by default
  - **Typing:** instance access is `T | None`, except `Opt[str]` and `Opt[LongStr]`, which stay `str` and `LongStr`. (`Req[T]` is always `T`.)
- `Local[T]` — transient field (not persisted); supports `default` and `py_check` callable
- `PK[T]` — primary key; if `T` is an `Entity`, creates a `Single` relation

**Relation markers:**
- `Single[Entity]` — one-to-one or many-to-one
- `Set[Entity]` — one-to-many or many-to-many

**Relation options** (`Single` and `Set`):
- `column` / `columns` — FK column name(s); on a many-to-many `Set`, the join-table column(s) holding this entity's key
- `reverse_column` / `reverse_columns` — join-table column(s) holding the related entity's key (many-to-many only)
- `fk_name` — override foreign key constraint name
- `table` — override join table name (many-to-many only)
- `nullable` — allow NULL in FK (Single only)
- `cascade_delete` — delete related rows on parent delete
- `owner` — ownership direction for one-to-one (Single only)

**Example:**
```python
class Order(Entity):
    id: PK[int]
    customer: Single[Customer] = Single(fk_name="fk_order__customer", cascade_delete=True)
    items: Set[OrderItem] = Set(cascade_delete=True)
    created: Req[datetime] = Req(precision=6)
    notes: Opt[str] = Opt(256)
    is_draft: Local[bool] = Local(default=True)
```

Fields **must be annotated**: a bare `notes = Opt[str](256)` assignment is not
registered as a field.

### Debugging & SQL Capture

#### Sync SQL capture (`capture_sql`)

Use `capture_sql` to assert on executed SQL in tests — no mocking required:

```python
from nextorm import capture_sql

with capture_sql() as queries:
    db.select(User).filter(User.active == True).fetch_all()

assert len(queries) == 1
assert "WHERE" in queries[0].sql
assert queries[0].params == [True]
```

Key properties of `capture_sql`:
- Returns a `list[CapturedQuery]`; each entry has `.sql` (str) and `.params` (list).
- **Sync only** — captures only queries issued by `Database` and `QuerySet`.
- Nesting is supported; only the **innermost** block captures queries.
- The list remains accessible after the `with` block exits.
- `str(captured_query)` formats as `"SQL  -- params: [...]"` for quick printing.

#### Async SQL capture (`async_capture_sql`)

For async code using `AsyncDatabase` and `AsyncQuerySet`, use `async_capture_sql`:

```python
from nextorm import async_capture_sql

async with async_capture_sql() as queries:
    await db.aselect(User).fetch_all()
    await db.aselect(Post).filter(Post.draft == False).fetch_all()

assert len(queries) == 2
assert "WHERE" in queries[1].sql
assert queries[1].params == [False]
```

Key properties of `async_capture_sql`:
- Uses `contextvars.ContextVar` so it works correctly across `await` boundaries.
- **Async only** — captures only queries from `AsyncDatabase` and `AsyncQuerySet`.
- Nesting is supported; only the **innermost** block captures queries.
- Each context captures independently into its own list.
- Works seamlessly with pytest's `@pytest.mark.asyncio` decorator.

#### Debug output

For human-readable debug output during development:

```python
from nextorm import sql_debugging

with sql_debugging():
    # All SQL + params printed to stdout (sync)
    db.select(Order).fetch_all()

# For async, use set_sql_debug(True) or sql_debugging() then check stdout:
from nextorm import set_sql_debug

set_sql_debug(True)
# async code will now also print SQL debug output
```

### Session and db_session

`db_session` is used for **both sync and async** contexts:
- Sync: `with db_session: ...`
- Async: `async with db_session: ...` (inside `async def`)

---

## Coding Conventions

- Type annotations on all public functions and methods (enforced by pyright/mypy).
- Use **`from __future__ import annotations`** at the top of every module.
- Deferred imports inside functions to break circular dependencies use
  `# noqa: PLC0415`.
- `TYPE_CHECKING` guards for imports only needed by the type checker.
- Use `cast()` rather than `# type: ignore` where possible; use
  `# type: ignore[<code>]` with an explicit code when cast is not enough.
- For pyright only errors, prefer `# pyright: ignore[<code>]`.
- 100% **branch** coverage is required — every `if`/`else` path must be exercised.
- One test file per feature area (`test_entity.py`, `test_composite_pk.py`, …).
- `asyncio_mode = "auto"` is set globally, so `async def test_…` functions need no
  `@pytest.mark.asyncio` marker.

---

## Quality Gates (required before finishing)

```bash
pdm run fix      # ruff check + fix if possible — no errors
pdm format       # ruff format — fix style
pdm typecheck    # pyright + mypy + verifytypes — no errors
pdm coverage     # pytest --cov — 100% branch coverage
pdm docs-html    # sphinx-build — 0 warnings
```

Any failure in any gate means the work is not complete.

**Database servers:** the PostgreSQL and MariaDB integration tests (`tests/providers/`, parts of `tests/test_database.py` and `tests/test_async_database.py`) are skipped when no server is reachable, and `pdm coverage` then stays below 100% for the provider code. Point them at your servers with `NEXTORM_POSTGRES_DSN` and `NEXTORM_MARIADB_HOST`/`_USER`/`_PASSWORD`/`_DATABASE`; `docs/developing.rst` shows how to set the servers up.

**CI** (`.github/workflows/ci.yml`): the `test` job runs lint, type checks and the SQLite tests on every Python version including PyPy. The `test-db` job starts PostgreSQL 18 and MariaDB 11.8 service containers (user, password and database `nextorm`/`nextorm`/`nextorm_test`, the defaults of the MariaDB tests), runs the whole suite on CPython 3.12–3.15 and enforces 100% branch coverage on Python 3.14 with `--cov-fail-under=100`. 100% is not reachable on Python 3.12, because the Python 3.13 bytecode handling in `generators.py` never runs there.

---

## Common Pitfalls

- **Circular imports** — `entity.py` is at the bottom of the import graph:
  `database.py`, `async_database.py`, `query.py` and `session.py` import it at module
  level.  `entity.py` must therefore reach them only through deferred
  `from x import y  # noqa: PLC0415` inside functions, or `TYPE_CHECKING` blocks
  for annotations.
- **Generic class syntax** — `class PK[T]:` (PEP 695 new-style generics) crashes
  Sphinx autodoc on Python 3.12+.  Document these markers manually in
  `docs/api/fields.rst` with `.. py:class::` directives.
- **`typing.ForwardRef` in annotations** — causes `sphinx.util.typing.stringify_annotation`
  to crash on Python 3.13.  Keep `ForwardRef` out of public type annotations.
- **`pdm coverage` vs `pdm test`** — always use `pdm coverage` to verify the
  100% requirement; `pdm test` does not report coverage.
- **`composite_key()` / `composite_index()`** — only registered when assigned to
  a class attribute (`_unq = composite_key("a", "b")`); a bare call does nothing.
- **`db.close()` vs `await db.close()`** — `Database.close()` is sync;
  `AsyncDatabase.close()` is a coroutine: `await db.close()`.  There is no
  `db.aclose()`.
- **Python 3.14 bytecode** — `generators.py` handles `LOAD_SMALL_INT` (optimized
  integer constants) and `POP_ITER` (loop cleanup).  On older Python versions,
  `LOAD_CONST` is used instead.  No action needed; bytecode decompiler is
  version-agnostic.  Branches for opcodes that only newer versions emit (e.g.
  `STORE_FAST_LOAD_FAST` since 3.13) are not covered on older Python versions, so
  check coverage on 3.13+.
- **Marker syntax** — Never use old `FieldSpec()`/`RelationSpec()` class-body
  syntax in new code.  Declare fields with an annotation and a marker call:
  `name: Req[str] = Req(...)`, `Opt(...)`, `Single(...)`, `Set(...)`, `Local(...)`.
- **`db_session` for both** — `db_session` works for sync and async;
  there is no `async_db_session`.  Use the same context manager for both.
- **Table management is destructive** — `drop_table`, `drop_all_tables`, and
  `Entity.drop_table()` are irreversible.  The default `with_all_data=False`
  guard raises `RuntimeError` when rows exist; always pass `with_all_data=True`
  intentionally.  `RelatedCollection.drop_table()` is only valid on M2M
  relations — calling it on O2M raises `RuntimeError`.
- **`disconnect()` vs `close()`** — `Database.disconnect()` drains the
  connection pool (useful before deleting a SQLite file); `Database.close()` is
  the full teardown (pool + metadata).  Call `disconnect()` when you only want
  to release open handles and keep the `Database` object reusable.  On
  `AsyncDatabase` both are coroutines.
