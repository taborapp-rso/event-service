"""Event Service application factory."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import routes
from app.api.errors import install_domain_error_handler
from app.application.events import reverify_registrations
from app.core.config import get_settings
from app.core.errors import install_error_handlers
from app.core.features import FeatureFlags
from app.core.health import build_health_router
from app.core.logging import install_request_logging, setup_logging
from app.core.metrics import setup_metrics
from app.infrastructure.db import check_db, get_engine, get_sessionmaker
from app.infrastructure.member_client import get_member_directory, get_service_token_provider
from app.infrastructure.repositories import SqlEventStore

logger = logging.getLogger(__name__)

DESCRIPTION = """
Dogodki Rodu bistre Savinje in prijave članov nanje.

Vse napake imajo obliko `{"error": {"code": "...", "message": "..."}}`.
Avtentikacija: `Authorization: Bearer <dostopni žeton Keycloak>`.
"""


async def run_reverification_once() -> int:
    async with get_sessionmaker()() as session:
        return await reverify_registrations(
            SqlEventStore(session), get_member_directory(), get_service_token_provider()
        )


async def _reverification_loop(interval: int) -> None:
    """Periodically re-checks registrations that were accepted while Member Service was down."""
    while True:
        await asyncio.sleep(interval)
        try:
            await run_reverification_once()
        except Exception:  # noqa: BLE001 - the loop must survive any failure
            logger.exception("re-verification run failed")


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings.log_level, settings.service_name)
    routes.flags = FeatureFlags(
        settings.features_file, routes.FEATURE_DEFAULTS, settings.features_reload_seconds
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        routes.flags.start()
        get_member_directory()  # creates the breaker so its metric is exported from the start
        task = asyncio.create_task(
            _reverification_loop(settings.reverify_interval_seconds), name="reverify-registrations"
        )
        yield
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await routes.flags.stop()
        await get_engine().dispose()

    app = FastAPI(
        title="TaborApp Event Service",
        version="1.0.0",
        description=DESCRIPTION,
        docs_url="/api/events/docs",
        redoc_url=None,
        openapi_url="/api/events/openapi.json",
        lifespan=lifespan,
    )
    if settings.cors_origin_list:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origin_list,
            allow_methods=["*"],
            allow_headers=["*"],
        )
    install_request_logging(app)
    install_error_handlers(app)
    install_domain_error_handler(app)
    setup_metrics(app)
    app.include_router(build_health_router(check_db, settings.service_name))
    app.include_router(routes.events)
    app.include_router(routes.registrations)
    return app


app = create_app()
