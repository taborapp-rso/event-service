"""Interfaces the application layer needs; implemented in the infrastructure layer."""

from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.domain.models import Event, MemberInfo, Registration


class MemberDirectoryUnavailableError(Exception):
    """Member Service cannot be reached (timeouts, 5xx, open circuit breaker)."""


class EventStore(Protocol):
    async def add_event(self, event: Event) -> None: ...
    async def save_event(self, event: Event) -> None: ...
    async def get_event(self, event_id: UUID, *, for_update: bool = False) -> Event | None: ...
    async def list_events(
        self,
        *,
        public_only: bool,
        starts_from: datetime | None,
        starts_to: datetime | None,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[Event, int]], int]: ...
    async def count_active_registrations(self, event_id: UUID) -> int: ...

    async def add_registration(self, registration: Registration) -> None: ...
    async def save_registration(self, registration: Registration) -> None: ...
    async def get_active_registration(self, event_id: UUID, member_sub: str) -> Registration | None: ...
    async def list_event_registrations(
        self, event_id: UUID, *, limit: int | None, offset: int
    ) -> tuple[list[Registration], int]: ...
    async def list_member_registrations(
        self, member_sub: str, *, limit: int, offset: int
    ) -> tuple[list[tuple[Registration, Event]], int]: ...
    async def list_unverified_registrations(self, limit: int) -> list[Registration]: ...

    async def commit(self) -> None: ...
    async def rollback(self) -> None: ...


class MemberDirectory(Protocol):
    async def get_status(self, sub: str, token: str) -> MemberInfo | None:
        """Returns None when the member has no profile.

        Raises MemberDirectoryUnavailableError when the Member Service cannot be reached.
        """
        ...


class ServiceTokenProvider(Protocol):
    async def get_token(self) -> str | None: ...
