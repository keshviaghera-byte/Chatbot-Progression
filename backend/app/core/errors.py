"""Application error type and the JSON error envelope used by every endpoint.

Envelope: {"error": {"code", "message", "retryable", "request_id"}}
"""

from __future__ import annotations

import socket
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_logger

log = get_logger(__name__)


class AppError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 400,
        retryable: bool = False,
        headers: dict[str, str] | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.retryable = retryable
        self.headers = headers
        self.details = details


def _request_id() -> str | None:
    return structlog.contextvars.get_contextvars().get("request_id")


def error_body(code: str, message: str, retryable: bool = False, **extra: Any) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "retryable": retryable,
            "request_id": _request_id(),
            **extra,
        }
    }


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            error_body(
                exc.code, exc.message, exc.retryable, **({"details": exc.details} if exc.details else {})
            ),
            exc.status_code,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        details = [
            {"loc": list(e.get("loc", [])), "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()
        ]
        return JSONResponse(error_body("validation_error", "Invalid request.", details=details), 422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return JSONResponse(error_body(code, str(exc.detail)), exc.status_code)

    async def _db_unavailable(_: Request, exc: Exception) -> JSONResponse:
        log.error("db_unavailable", error_type=type(exc).__name__)
        return JSONResponse(
            error_body("db_unavailable", "The database is temporarily unavailable.", retryable=True), 503
        )

    # socket.gaierror: the DB host name does not resolve (its container is stopped; V6 fault tests).
    for exc_type in (OperationalError, InterfaceError, ConnectionError, TimeoutError, socket.gaierror):
        app.add_exception_handler(exc_type, _db_unavailable)

    # V6: the pool waiting too long for a connection is an outage too.
    app.add_exception_handler(SQLAlchemyTimeoutError, _db_unavailable)

    @app.exception_handler(DBAPIError)
    async def _dbapi(request: Request, exc: DBAPIError) -> JSONResponse:
        if exc.connection_invalidated or is_connection_problem(exc):
            return await _db_unavailable(request, exc)
        log.exception("db_error", error_type=type(exc.orig).__name__)
        return JSONResponse(error_body("internal_error", "An unexpected error occurred."), 500)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        if is_connection_problem(exc):  # e.g. a raw asyncpg error while the database restarts
            return await _db_unavailable(request, exc)
        log.exception("unhandled_error", error_type=type(exc).__name__)
        return JSONResponse(error_body("internal_error", "An unexpected error occurred."), 500)


# Names of asyncpg errors that mean "the connection is gone or the server is not accepting it" (matched by
# name so this module doesn't import the driver): server shutting down or starting, connection lost.
_CONNECTION_ERROR_NAMES = {
    "AdminShutdownError",
    "CannotConnectNowError",
    "CrashShutdownError",
    "ConnectionDoesNotExistError",
    "ConnectionFailureError",
    "PostgresConnectionError",
    "InterfaceError",
    "ConnectionRejectionError",
}


def is_connection_problem(exc: BaseException) -> bool:
    """V6 fault tests: True when anything in the exception's cause chain says the database connection
    failed (as opposed to a bug or a bad query), so the user gets a retryable 503 instead of a 500."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ConnectionError | TimeoutError | socket.gaierror | SQLAlchemyTimeoutError):
            return True
        if any(c.__name__ in _CONNECTION_ERROR_NAMES for c in type(current).__mro__):
            return True
        orig = getattr(current, "orig", None)
        current = (
            orig
            if isinstance(orig, BaseException) and id(orig) not in seen
            else (current.__cause__ or current.__context__)
        )
    return False
