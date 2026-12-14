"""HTTP adapters: Member Service client and the service-account token provider."""

import logging
import time
from functools import lru_cache

import httpx

from app.application.ports import MemberDirectoryUnavailableError
from app.core.config import Settings, get_settings
from app.core.resilience import DownstreamUnavailableError, ResilientClient
from app.domain.models import MemberInfo

logger = logging.getLogger(__name__)


class MemberServiceClient:
    """GET /internal/members/{sub}/status with timeout, retry and circuit breaker."""

    def __init__(self, settings: Settings) -> None:
        self._http = ResilientClient(
            "member-service",
            settings.member_service_url,
            timeout_ms=settings.http_timeout_ms,
            retry_attempts=settings.retry_attempts,
            cb_fail_max=settings.cb_fail_max,
            cb_reset_seconds=settings.cb_reset_seconds,
        )

    async def get_status(self, sub: str, token: str) -> MemberInfo | None:
        try:
            resp = await self._http.request(
                "GET", f"/internal/members/{sub}/status", headers={"Authorization": f"Bearer {token}"}
            )
        except DownstreamUnavailableError as exc:
            raise MemberDirectoryUnavailableError(str(exc)) from exc
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise MemberDirectoryUnavailableError(f"unexpected status {resp.status_code}")
        body = resp.json()
        return MemberInfo(sub=body["sub"], status=body["status"], first_name=body["first_name"],
                          last_name=body["last_name"])


class KeycloakServiceToken:
    """Client-credentials token of the `event-service` client (used by the background job)."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._token: str | None = None
        self._expires = 0.0

    async def get_token(self) -> str | None:
        if not self._settings.service_client_secret:
            return None
        if self._token and time.monotonic() < self._expires:
            return self._token
        try:
            async with httpx.AsyncClient(timeout=self._settings.http_timeout_ms / 1000 + 2) as client:
                resp = await client.post(
                    self._settings.token_url,
                    data={
                        "grant_type": "client_credentials",
                        "client_id": self._settings.service_client_id,
                        "client_secret": self._settings.service_client_secret,
                    },
                )
            resp.raise_for_status()
            body = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("could not obtain service token: %s", exc)
            return None
        self._token = body["access_token"]
        self._expires = time.monotonic() + max(5, int(body.get("expires_in", 60)) - 15)
        return self._token


@lru_cache
def get_member_directory() -> MemberServiceClient:
    return MemberServiceClient(get_settings())


@lru_cache
def get_service_token_provider() -> KeycloakServiceToken:
    return KeycloakServiceToken(get_settings())
