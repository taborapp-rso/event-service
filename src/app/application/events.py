"""Event and registration use cases."""

import csv
import io
import logging
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID, uuid4

from prometheus_client import Counter

from app.application.ports import (
    EventStore,
    MemberDirectory,
    MemberDirectoryUnavailableError,
    ServiceTokenProvider,
)
from app.domain.errors import (
    ConflictError,
    DomainError,
    ForbiddenError,
    NotFoundError,
    ServiceUnavailableError,
)
from app.domain.models import Event, EventStatus, Registration, utcnow, validate_period

logger = logging.getLogger(__name__)

EVENT_REGISTRATIONS = Counter(
    "taborapp_event_registrations_total",
    "Event registration attempts by result",
    ["result"],
)


class DuplicateRegistrationError(Exception):
    """Raised by the store when the unique index on active registrations is violated."""


@dataclass
class Caller:
    sub: str
    name: str
    token: str
    can_see_private: bool = False


@dataclass
class EventData:
    title: str
    description: str
    location: str
    starts_at: datetime
    ends_at: datetime
    contact_name: str
    contact_email: str
    capacity: int | None
    is_public: bool


class EventService:
    def __init__(self, store: EventStore, members: MemberDirectory) -> None:
        self._store = store
        self._members = members

    # --- events ------------------------------------------------------------------------

    async def list_events(
        self,
        *,
        include_private: bool,
        starts_from: datetime | None,
        starts_to: datetime | None,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[Event, int]], int]:
        return await self._store.list_events(
            public_only=not include_private, starts_from=starts_from, starts_to=starts_to,
            limit=limit, offset=offset,
        )

    async def get_event(self, event_id: UUID, *, include_private: bool) -> tuple[Event, int]:
        event = await self._store.get_event(event_id)
        if not event or (not event.is_public and not include_private):
            raise NotFoundError("Dogodek ne obstaja.", "event_not_found")
        return event, await self._store.count_active_registrations(event_id)

    async def create_event(self, data: EventData) -> Event:
        validate_period(data.starts_at, data.ends_at)
        now = utcnow()
        event = Event(id=uuid4(), status=EventStatus.SCHEDULED, created_at=now, updated_at=now,
                      **data.__dict__)
        await self._store.add_event(event)
        await self._store.commit()
        return event

    async def _locked_event(self, event_id: UUID) -> Event:
        event = await self._store.get_event(event_id, for_update=True)
        if not event:
            raise NotFoundError("Dogodek ne obstaja.", "event_not_found")
        return event

    async def update_event(self, event_id: UUID, data: EventData) -> tuple[Event, int]:
        validate_period(data.starts_at, data.ends_at)
        event = await self._locked_event(event_id)
        active = await self._store.count_active_registrations(event_id)
        if data.capacity is not None and data.capacity < active:
            raise ConflictError(
                f"Kapaciteta ne more biti manjša od števila prijavljenih ({active}).", "capacity_too_low"
            )
        for field, value in data.__dict__.items():
            setattr(event, field, value)
        event.updated_at = utcnow()
        await self._store.save_event(event)
        await self._store.commit()
        return event, active

    async def reschedule_event(self, event_id: UUID, starts_at: datetime, ends_at: datetime) -> tuple[Event, int]:
        event = await self._locked_event(event_id)
        event.reschedule(starts_at, ends_at)
        await self._store.save_event(event)
        await self._store.commit()
        return event, await self._store.count_active_registrations(event_id)

    async def cancel_event(self, event_id: UUID) -> tuple[Event, int]:
        event = await self._locked_event(event_id)
        event.cancel()
        await self._store.save_event(event)
        await self._store.commit()
        return event, await self._store.count_active_registrations(event_id)

    # --- registrations -----------------------------------------------------------------

    async def register(self, event_id: UUID, caller: Caller) -> tuple[Registration, bool]:
        """Key use case. Returns (registration, degraded)."""
        try:
            registration, degraded = await self._register(event_id, caller)
        except DomainError as exc:
            EVENT_REGISTRATIONS.labels(result=exc.code).inc()
            raise
        EVENT_REGISTRATIONS.labels(result="degraded" if degraded else "success").inc()
        return registration, degraded

    async def _register(self, event_id: UUID, caller: Caller) -> tuple[Registration, bool]:
        # Step 2-3: ask the Member Service (timeout + retry + circuit breaker inside the adapter).
        degraded = False
        member_name = caller.name
        try:
            info = await self._members.get_status(caller.sub, caller.token)
        except MemberDirectoryUnavailableError as exc:
            # Fallback: trust the `clan` role from the token, verify later in the background.
            logger.warning("member-service unavailable, accepting registration unverified: %s", exc)
            degraded = True
        else:
            if info is None or not info.is_active:
                raise ForbiddenError("Na dogodke se lahko prijavijo samo potrjeni člani.", "member_not_active")
            member_name = info.full_name or caller.name

        # Step 4: one transaction; the event row is locked so capacity cannot be oversubscribed.
        event = await self._store.get_event(event_id, for_update=True)
        if not event or (not event.is_public and not caller.can_see_private):
            raise NotFoundError("Dogodek ne obstaja.", "event_not_found")
        if await self._store.get_active_registration(event_id, caller.sub):
            raise ConflictError("Na ta dogodek ste že prijavljeni.", "already_registered")
        event.ensure_open_for_registration(await self._store.count_active_registrations(event_id), utcnow())
        registration = Registration(
            id=uuid4(), event_id=event_id, member_sub=caller.sub, member_name=member_name,
            verified=not degraded, created_at=utcnow(),
        )
        try:
            await self._store.add_registration(registration)
            await self._store.commit()
        except DuplicateRegistrationError as exc:
            await self._store.rollback()
            raise ConflictError("Na ta dogodek ste že prijavljeni.", "already_registered") from exc
        return registration, degraded

    async def unregister(self, event_id: UUID, member_sub: str) -> None:
        registration = await self._store.get_active_registration(event_id, member_sub)
        if not registration:
            raise NotFoundError("Na ta dogodek niste prijavljeni.", "registration_not_found")
        registration.cancelled_at = utcnow()
        await self._store.save_registration(registration)
        await self._store.commit()

    async def my_registrations(
        self, member_sub: str, *, limit: int, offset: int
    ) -> tuple[list[tuple[Registration, Event]], int]:
        return await self._store.list_member_registrations(member_sub, limit=limit, offset=offset)

    async def event_registrations(
        self, event_id: UUID, *, limit: int | None, offset: int
    ) -> tuple[list[Registration], int]:
        if not await self._store.get_event(event_id):
            raise NotFoundError("Dogodek ne obstaja.", "event_not_found")
        return await self._store.list_event_registrations(event_id, limit=limit, offset=offset)

    async def event_registrations_csv(self, event_id: UUID) -> str:
        registrations, _ = await self.event_registrations(event_id, limit=None, offset=0)
        out = io.StringIO()
        writer = csv.writer(out, delimiter=";")
        writer.writerow(["ime", "sub", "preverjeno", "prijavljen"])
        for r in registrations:
            writer.writerow([r.member_name, r.member_sub, "da" if r.verified else "ne",
                             r.created_at.isoformat()])
        return out.getvalue()


async def reverify_registrations(
    store: EventStore, members: MemberDirectory, tokens: ServiceTokenProvider, batch_size: int = 100
) -> int:
    """Re-checks registrations accepted in degraded mode. Returns how many were resolved."""
    pending = await store.list_unverified_registrations(batch_size)
    if not pending:
        return 0
    token = await tokens.get_token()
    if not token:
        logger.warning("no service token available, %d registrations stay unverified", len(pending))
        return 0
    resolved = 0
    for registration in pending:
        try:
            info = await members.get_status(registration.member_sub, token)
        except MemberDirectoryUnavailableError:
            logger.info("member-service still unavailable, re-verification postponed")
            break
        if info is not None and info.is_active:
            registration.verified = True
            registration.member_name = info.full_name or registration.member_name
        else:
            registration.cancelled_at = utcnow()
            logger.warning("registration %s cancelled: member %s is not active",
                           registration.id, registration.member_sub)
        await store.save_registration(registration)
        resolved += 1
    await store.commit()
    if resolved:
        logger.info("re-verified %d registrations", resolved)
    return resolved


def registrations_disabled() -> ServiceUnavailableError:
    return ServiceUnavailableError("Prijave na dogodke so trenutno izklopljene.", "registrations_disabled")
