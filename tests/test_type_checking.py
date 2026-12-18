"""Static type assertions for public NextORM APIs."""

from __future__ import annotations

from typing import TYPE_CHECKING

from nextorm import PK, Entity, LongStr, Opt, Req

if TYPE_CHECKING:
    from datetime import datetime
    from typing import assert_type

    from nextorm.expr import ColumnExpr

    class LookupEntity(Entity):
        id: PK[int]

    assert_type(LookupEntity[1], LookupEntity)

    class FieldTypesEntity(Entity):
        id: PK[int]
        name: Req[str]
        created: Req[datetime]
        cancelled_at: Opt[datetime]
        score: Opt[int]
        subtitle: Opt[str]
        body: Opt[LongStr]

    # Required fields read as their plain type ...
    assert_type(FieldTypesEntity[1].name, str)
    assert_type(FieldTypesEntity[1].created, datetime)
    # ... optional fields may be ``None`` ...
    assert_type(FieldTypesEntity[1].cancelled_at, datetime | None)
    assert_type(FieldTypesEntity[1].score, int | None)
    # ... except strings, which are stored as empty strings instead of NULL.
    assert_type(FieldTypesEntity[1].subtitle, str)
    assert_type(FieldTypesEntity[1].body, LongStr)
    # Class-level access builds query expressions for every field kind.
    assert_type(FieldTypesEntity.name, ColumnExpr)
    assert_type(FieldTypesEntity.cancelled_at, ColumnExpr)
