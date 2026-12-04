"""Domain errors and their HTTP mapping."""
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError

log = logging.getLogger("app.errors")


class DomainError(Exception):
    """A business-rule violation. `code` is a stable machine-readable string for clients."""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def not_found(what: str) -> DomainError:
    return DomainError(404, "NOT_FOUND", f"{what} not found")


def install_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError):
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code, "detail": exc.message})

    @app.exception_handler(OperationalError)
    async def database_unavailable(request: Request, exc: OperationalError):
        # CP choice: without the primary database we cannot guarantee "no double booking",
        # so we refuse writes and reads instead of answering from a possibly stale copy.
        log.warning("database unavailable: %s", exc.orig)
        return JSONResponse(
            status_code=503,
            headers={"Retry-After": "2"},
            content={"code": "DB_UNAVAILABLE", "detail": "Database unavailable, retry later"},
        )
