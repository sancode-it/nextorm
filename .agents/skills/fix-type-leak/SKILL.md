---
name: fix-type-leak
description: 'Fix type errors leaking from NextORM into consumer apps. Use when a consumer app raises a type error that originates in the NextORM library — not in the consumer code. Use for: type: ignore in consumer app code caused by NextORM, pyright or mypy errors (type errors) pointing at nextorm imports, incorrect return types on QuerySet/Entity methods, missing overloads, incorrect generic bounds, suppressed type errors in NextORM source, untyped public API.'
argument-hint: 'Paste the type error or describe the affected NextORM API'
---

# Fix NextORM Type Leak

Consumer apps must never need `# type: ignore` comments because of NextORM.
Any type error that originates in the NextORM library is a bug in NextORM, not
in the consumer.

## When to Use

- A consumer app gets a pyright or mypy error on a line that imports or calls
  a NextORM API (e.g. `db.select(...)`, `Entity.aget()`, a field access).
- A consumer reports they had to add `# type: ignore` to work around NextORM.
- A public method, property, or generic class has a return type of `Any` or
  is missing type annotations entirely.
- A public symbol is not exported from `nextorm/__init__.py`.

## Procedure

### 1. Reproduce the Error

```bash
# From the consumer app, run both type checkers — record the full error:
pyright .
mypy .

# From the NextORM repo, attempt to confirm it's a NextORM problem:
cd /path/to/nextorm
pdm typecheck
```

`pdm typecheck` passing does **not** guarantee the type is correct for consumers.
NextORM source may suppress errors internally with `# type: ignore` or
`# pyright: ignore` comments that hide the root cause.

**Find suppression comments:**

```bash
# List every suppression comment in the NextORM source:
grep -rn 'type: ignore\|pyright: ignore' nextorm/
```

**Check the completeness of the public API with pyright:**

```bash
# verifytypes checks public API type completeness (missing annotations, Any leaks)
pdm verifytypes
```

It must report no errors (it is part of `pdm typecheck`). Missing docstrings
are only warnings. Use `--outputjson` to group the findings by kind.

**Temporarily strip all suppression comments for diagnosis** (restore afterwards;
pyright has no flag to ignore suppression comments globally):

```bash
# Strip type: ignore comments from a specific file, run pyright, then restore:
cp nextorm/query.py nextorm/query.py.bak
sed -i 's/  # type: ignore\[[^]]*\]//g; s/  # pyright: ignore\[[^]]*\]//g' nextorm/query.py
pyright nextorm/query.py
mv nextorm/query.py.bak nextorm/query.py
```

If the consumer error points at a symbol that has nearby suppression comments
in NextORM, those comments may be masking the real type problem. Remove or
narrow them as part of the fix.

### 2. Locate the Failing API

Identify the exact public symbol that the consumer uses:
- What module is it imported from? (e.g. `from nextorm import QuerySet`)
- Is it a method, property, class, or overload?
- What type does pyright/mypy infer vs. what is expected?

Check in this order:
1. `nextorm/__init__.py` — Is the symbol re-exported correctly?
2. The source file that defines it — Is the annotation correct and complete?

Note: NextORM ships with `py.typed` and has no stub files of its own.
The `stubs/` directory only contains stubs for third-party dependencies
(e.g. `asyncmy`). Do not create or modify stubs for NextORM itself.

### 3. Common Fixes

#### Missing return type annotation

Add the return type. Never use `Any` in a public signature:

```python
# Bad
def fetch_all(self): ...


# Good
def fetch_all(self) -> list[T]: ...
```

#### Incorrect generic parameter

Check that `TypeVar` bounds are tight enough and that the class uses PEP 695
new-style generics (`class QuerySet[T]:`) consistently:

```python
# Bad — T is unconstrained, infers as Unknown in consumer
class QuerySet[T]:
    def get(self) -> T: ...


# Good — if T must be an Entity subclass, bound it
class QuerySet[ET: Entity]:
    def get(self) -> ET: ...
```

#### Attribute without a class-level annotation

`self.name = name` in `__init__` (typically together with `__slots__`) makes
`verifytypes` report `Type is missing type annotation and could be inferred
differently by type checkers`. Worse, pyright then treats the whole class as
ambiguous and every signature that mentions it as "partially unknown"
(parameters, return types and even the metaclass of a class that uses it). One
such attribute can cause dozens of findings, so fix these first. Declare the
attribute at class level (valid with `__slots__`, an annotation creates no
class attribute):

```python
class FieldInfo:
    __slots__ = ("name", "py_type", "spec")

    name: str
    py_type: type
    spec: FieldSpec

    def __init__(self, name: str, py_type: type, spec: FieldSpec) -> None:
        self.name = name
        ...
```

#### Missing overload for multi-signature methods

When a method can return different types based on arguments, use `@overload`.
`Opt.__get__` in `nextorm/fields.py` is a complete example. Its return type
depends on the class-level and on the field's type argument (`self: Opt[str]`):

```python
class Opt[T: OptAttrValue](Field[T]):
    @overload
    def __get__(self, obj: None, owner: type) -> ColumnExpr: ...
    @overload
    def __get__(self: Opt[LongStr], obj: Any, owner: type | None) -> LongStr: ...
    @overload
    def __get__(self: Opt[str], obj: Any, owner: type | None) -> str: ...
    @overload
    def __get__(self, obj: Any, owner: type | None) -> T | None: ...
    def __get__(self: Opt[Any], obj: Any, owner: type | None = None) -> object:
        raise NotImplementedError
```

- Put the most specific overload first.
- A subclass cannot widen the return type of an inherited method. `Req` and `Opt`
  each define `__get__` instead of inheriting it from `Field`.
- Keep the implementation signature loose (`self: Opt[Any]`, `-> object`), or
  pyright reports it as inconsistent with the self-typed overloads.

#### Symbol not exported from `__init__.py`

Consumer gets `Module has no attribute "X"`. Import it in `nextorm/__init__.py`
(absolute imports) and add it to `__all__`:

```python
from nextorm.query import QuerySet

__all__ = [
    ...,
    "QuerySet",
]
```

#### Not fixable in NextORM: `x = Entity[pk]` under mypy

mypy treats a bare `name = Cls[...]` assignment as a type alias for every class
except enums (`TypeInfo.is_enum`), whatever the metaclass or `__class_getitem__`
does, and reports `"Cls" expects no type arguments`. Pyright is not affected.
Do not try to fix this in NextORM; consumers annotate the variable
(`user: User = User[1]`). It is documented in `docs/queries.rst`.

### 4. Verify Fix

Run the full quality gate — all must pass before the fix is complete:

```bash
cd /path/to/nextorm
pdm run fix        # auto-fix ruff issues
pdm format         # format
pdm typecheck      # pyright + mypy — MUST report 0 errors
pdm coverage       # all tests pass, 100% branch coverage (needs the database servers, see AGENTS.md)
```

Then verify in the consumer app:

```bash
cd /path/to/consumer
pyright .          # no errors on the previously-failing line
mypy .             # no errors on the previously-failing line
```

### 5. Add a Regression Test

Type correctness is not covered by pytest alone. Add `assert_type` checks to
`tests/test_type_checking.py` so future changes can't re-introduce the
regression. They live in an `if TYPE_CHECKING:` block: only the type checkers
evaluate them, so they don't affect coverage.

```python
# tests/test_type_checking.py
from __future__ import annotations

from typing import TYPE_CHECKING

from nextorm import PK, Entity, Opt

if TYPE_CHECKING:
    from datetime import datetime
    from typing import assert_type

    class MyEntity(Entity):
        id: PK[int]
        cancelled_at: Opt[datetime]

    assert_type(MyEntity[1], MyEntity)  # must not be Any
    assert_type(MyEntity[1].cancelled_at, datetime | None)
```

Pyright and mypy both honour `assert_type` and will fail if the inferred type
doesn't match. Use the expression directly: under mypy a bare
`entity = MyEntity[1]` would be taken for a type alias (see above).

## Quick Checklist

- [ ] Reproduced the error in the consumer app
- [ ] Confirmed the error originates in NextORM, not the consumer
- [ ] Identified the exact public symbol and its source file (no NextORM stubs — fix the source directly)
- [ ] Applied one of the common fixes above
- [ ] `pdm typecheck` passes with 0 errors
- [ ] `pdm coverage` passes with 100% branch coverage
- [ ] Consumer app pyright/mypy passes with no `# type: ignore` needed
- [ ] Regression test added with `assert_type`
