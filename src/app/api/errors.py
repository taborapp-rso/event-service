"""Maps domain exceptions to HTTP responses in the uniform error envelope."""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.errors import error_body
from app.domain.errors import (
    BadRequestError,
    ConflictError,
    DomainError,
    ForbiddenError,
    NotFoundError,
    RuleViolationError,
    ServiceUnavailableError,
)

_STATUS: dict[type[DomainError], int] = {
    BadRequestError: 400,
    ForbiddenError: 403,
    NotFoundError: 404,
    ConflictError: 409,
    RuleViolationError: 422,
    ServiceUnavailableError: 503,
}


def install_domain_error_handler(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _domain_error(_: Request, exc: DomainError) -> JSONResponse:
        status = next((s for cls, s in _STATUS.items() if isinstance(exc, cls)), 400)
        return JSONResponse(status_code=status, content=error_body(exc.code, exc.message))
