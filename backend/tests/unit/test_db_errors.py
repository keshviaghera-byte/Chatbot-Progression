"""V6 fault tests: which database errors are an outage (503) rather than a bug (500)."""

from __future__ import annotations

import socket

from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.core.errors import is_connection_problem


class AdminShutdownError(Exception):  # stands in for asyncpg's error when Postgres is stopping
    pass


class UniqueViolationError(Exception):  # a real query problem
    pass


def wrapped(orig: Exception) -> DBAPIError:
    return DBAPIError("SELECT 1", {}, orig)


def test_connection_failures_anywhere_in_the_chain() -> None:
    assert is_connection_problem(wrapped(AdminShutdownError("terminating connection")))
    assert is_connection_problem(socket.gaierror(-2, "Name or service not known"))
    assert is_connection_problem(PoolTimeout("QueuePool limit reached"))
    try:
        try:
            raise ConnectionRefusedError("refused")
        except ConnectionRefusedError as inner:
            raise RuntimeError("while saving") from inner
    except RuntimeError as outer:
        assert is_connection_problem(outer)


def test_real_query_errors_stay_errors() -> None:
    assert not is_connection_problem(wrapped(UniqueViolationError("duplicate key")))
    assert not is_connection_problem(ProgrammingError("SELECT x", {}, Exception("no such column")))
    assert not is_connection_problem(ValueError("bug"))
