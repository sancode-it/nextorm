"""Shared pytest configuration and fixtures for the nextorm test suite."""

from __future__ import annotations

import weakref
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


@pytest.fixture(autouse=True)
async def _restore_database_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[None, None]:  # pyright: ignore[reportUnusedFunction]
    """Close test databases and restore the global registry after each test.

    Tests commonly create AsyncDatabase objects without closing them. Closing
    them here prevents worker-thread warnings and registry pollution.
    """
    from nextorm.async_database import AsyncDatabase  # noqa: PLC0415
    from nextorm.database import _database_registry  # noqa: PLC0415

    snapshot = list(_database_registry)
    instances: weakref.WeakSet[AsyncDatabase] = weakref.WeakSet()
    original_init = AsyncDatabase.__init__

    def init(self: AsyncDatabase, *args: Any, **kwargs: Any) -> None:
        original_init(self, *args, **kwargs)
        instances.add(self)

    monkeypatch.setattr(AsyncDatabase, "__init__", init)
    yield
    for db in list(instances):
        await db.close()
    # Remove any entries added during the test that weren't there before.
    _database_registry[:] = snapshot
