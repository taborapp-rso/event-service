"""Uniform error envelope: {"error": {"code": "...", "message": "..."}}."""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class ErrorBody(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorBody


_DEFAULTS: dict[int, tuple[str, str]] = {
    400: ("bad_request", "Neveljavna zahteva."),
    401: ("unauthorized", "Manjka ali neveljaven dostopni žeton."),
    403: ("forbidden", "Nimate pravic za to dejanje."),
    404: ("not_found", "Vir ne obstaja."),
    409: ("conflict", "Zahteva je v sporu s trenutnim stanjem."),
    422: ("validation_error", "Podatki niso veljavni."),
    503: ("service_unavailable", "Storitev trenutno ni na voljo."),
}

_HTTP_CODES = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "validation_error",
    503: "service_unavailable",
}


def error_body(code: str, message: str) -> dict[str, Any]:
    return {"error": {"code": code, "message": message}}


def error_responses(*codes: int, **overrides: str) -> dict[int | str, dict[str, Any]]:
    """OpenAPI documentation of error responses. Override text with e.g. `e409="..."`."""
    out: dict[int | str, dict[str, Any]] = {}
    for status in codes:
        code, message = _DEFAULTS[status]
        message = overrides.get(f"e{status}", message)
        out[status] = {
            "model": ErrorResponse,
            "description": message,
            "content": {"application/json": {"example": error_body(code, message)}},
        }
    return out


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=error_body(exc.code, exc.message))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _HTTP_CODES.get(exc.status_code, "http_error")
        return JSONResponse(status_code=exc.status_code, content=error_body(code, str(exc.detail)))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        parts = []
        for err in exc.errors():
            loc = ".".join(str(p) for p in err.get("loc", ()) if p not in ("body", "query", "path"))
            parts.append(f"{loc}: {err.get('msg')}" if loc else str(err.get("msg")))
        message = "Podatki niso veljavni: " + "; ".join(parts)
        return JSONResponse(status_code=422, content=error_body("validation_error", message))

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error", exc_info=exc)
        return JSONResponse(status_code=500, content=error_body("internal_error", "Nepričakovana napaka."))
