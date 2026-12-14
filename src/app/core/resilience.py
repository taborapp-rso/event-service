"""Resilient HTTP client for calls to other services: timeout + retry + circuit breaker."""

import logging
import time
from typing import Any

import httpx
import pybreaker
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.core.logging import REQUEST_ID_HEADER, request_id_var
from app.core.metrics import CIRCUIT_BREAKER_STATE, DOWNSTREAM_REQUEST_DURATION

logger = logging.getLogger(__name__)

_STATE_VALUE = {"closed": 0, "half-open": 1, "open": 2}
_clients: dict[str, "ResilientClient"] = {}


class DownstreamUnavailableError(Exception):
    """The downstream service could not be reached (or the breaker is open)."""

    def __init__(self, target: str, reason: str) -> None:
        super().__init__(f"{target} unavailable: {reason}")
        self.target = target
        self.reason = reason


class _RetryableError(Exception):
    """Network error or 5xx response - worth another attempt."""


class _FailureMarker(Exception):
    """Used only to report a failed attempt to the breaker."""


def _raise_failure() -> None:
    raise _FailureMarker()


class _Listener(pybreaker.CircuitBreakerListener):
    def __init__(self, target: str) -> None:
        self.target = target
        self.opened_at = 0.0

    def state_change(self, cb: pybreaker.CircuitBreaker, old_state: Any, new_state: Any) -> None:
        if new_state.name == "open":
            self.opened_at = time.monotonic()
        CIRCUIT_BREAKER_STATE.labels(self.target).set(_STATE_VALUE.get(new_state.name, 0))
        logger.warning(
            "circuit breaker %s: %s -> %s", self.target, getattr(old_state, "name", None), new_state.name
        )


class ResilientClient:
    """Each attempt is guarded by the breaker; network errors and 5xx are retried with backoff."""

    def __init__(
        self,
        target: str,
        base_url: str,
        *,
        timeout_ms: int,
        retry_attempts: int,
        cb_fail_max: int,
        cb_reset_seconds: int,
    ) -> None:
        self.target = target
        self._retry_attempts = max(1, retry_attempts)
        self._reset_seconds = cb_reset_seconds
        self._listener = _Listener(target)
        self.breaker = pybreaker.CircuitBreaker(
            fail_max=cb_fail_max, reset_timeout=cb_reset_seconds, listeners=[self._listener], name=target
        )
        self._client = httpx.AsyncClient(base_url=base_url, timeout=timeout_ms / 1000)
        CIRCUIT_BREAKER_STATE.labels(target).set(0)
        _clients[target] = self

    @property
    def state(self) -> str:
        return self.breaker.current_state

    async def aclose(self) -> None:
        await self._client.aclose()

    async def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """Returns any response below 500. Raises DownstreamUnavailableError otherwise."""
        headers = dict(kwargs.pop("headers", None) or {})
        request_id = request_id_var.get()
        if request_id:
            headers.setdefault(REQUEST_ID_HEADER, request_id)
        try:
            async for attempt in AsyncRetrying(
                stop=stop_after_attempt(self._retry_attempts),
                wait=wait_exponential(multiplier=0.1, max=2),
                retry=retry_if_exception_type(_RetryableError),
                reraise=True,
            ):
                with attempt:
                    return await self._attempt(method, url, headers=headers, **kwargs)
        except _RetryableError as exc:
            raise DownstreamUnavailableError(self.target, str(exc)) from exc
        raise DownstreamUnavailableError(self.target, "no attempt made")  # pragma: no cover

    async def _attempt(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        self._admit()
        started = time.perf_counter()
        try:
            response = await self._client.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            self._record(failure=True)
            raise _RetryableError(f"{type(exc).__name__}: {exc}") from exc
        finally:
            DOWNSTREAM_REQUEST_DURATION.labels(self.target).observe(time.perf_counter() - started)
        if response.status_code >= 500:
            self._record(failure=True)
            raise _RetryableError(f"HTTP {response.status_code}")
        self._record(failure=False)
        return response

    def _admit(self) -> None:
        """Fail fast while open; let one trial call through once the reset timeout has elapsed."""
        if self.breaker.current_state == "open":
            if time.monotonic() - self._listener.opened_at < self._reset_seconds:
                raise DownstreamUnavailableError(self.target, "circuit breaker open")
            self.breaker.half_open()

    def _record(self, *, failure: bool) -> None:
        try:
            self.breaker.call(_raise_failure if failure else _noop)
        except (pybreaker.CircuitBreakerError, _FailureMarker):
            pass


def _noop() -> None:
    return None


def breaker_states() -> dict[str, str]:
    """Informational snapshot for the readiness endpoint."""
    return {target: client.state for target, client in _clients.items()}
