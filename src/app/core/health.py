"""Liveness and readiness endpoints.

Liveness has no external dependencies. Readiness checks only this service's own database;
other microservices are deliberately NOT checked (to avoid cascading outages) - circuit
breaker states are included purely as information.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.core.resilience import breaker_states


def build_health_router(check_db: Callable[[], Awaitable[None]], service: str) -> APIRouter:
    router = APIRouter(tags=["health"])

    @router.get("/health/live", summary="Liveness", description="Vrne 200, če proces teče.")
    async def live() -> dict[str, str]:
        return {"status": "ok", "service": service}

    @router.get(
        "/health/ready",
        summary="Readiness",
        description="Preveri povezavo do lastne baze (SELECT 1). Ob napaki vrne 503.",
        responses={
            200: {"content": {"application/json": {"example": {
                "status": "ready", "checks": {"database": "ok"}, "circuit_breakers": {}}}}},
            503: {"description": "Baza ni dosegljiva", "content": {"application/json": {"example": {
                "status": "not_ready", "checks": {"database": "error: TimeoutError"},
                "circuit_breakers": {}}}}},
        },
    )
    async def ready() -> JSONResponse:
        body: dict[str, Any] = {"status": "ready", "checks": {}, "circuit_breakers": breaker_states()}
        try:
            await asyncio.wait_for(check_db(), timeout=2.0)
            body["checks"]["database"] = "ok"
            return JSONResponse(body)
        except Exception as exc:  # noqa: BLE001 - any failure means "not ready"
            body["status"] = "not_ready"
            body["checks"]["database"] = f"error: {type(exc).__name__}: {exc}"[:300]
            return JSONResponse(body, status_code=503)

    return router
