from __future__ import annotations

import sqlite3
from types import TracebackType
from typing import TYPE_CHECKING



class RevisionConflictError(RuntimeError):
    """The managed configuration changed after a client read it."""


class SQLiteUnitOfWork:
    """Transaction boundary shared by SQLite repositories."""

    def __init__(self, connection: sqlite3.Connection, *, immediate: bool = True) -> None:
        self.connection = connection
        self.immediate = immediate
        self._finished = False

    def __enter__(self) -> "SQLiteUnitOfWork":
        self.connection.execute("BEGIN IMMEDIATE" if self.immediate else "BEGIN")
        return self

    def commit(self) -> None:
        if not self._finished:
            self.connection.commit()
            self._finished = True

    def rollback(self) -> None:
        if not self._finished:
            self.connection.rollback()
            self._finished = True

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()


# There is one store. What a caller may use is decided by its own constructor
# and tests, not by a second list of every method.
if TYPE_CHECKING:
    from .database import Database as ControlPlaneRepository
    from .database import Database as ManagedConfigRepository
    from .database import Database as RuntimeRepository
else:
    ControlPlaneRepository = ManagedConfigRepository = RuntimeRepository = object
