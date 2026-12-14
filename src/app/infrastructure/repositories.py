"""SQLAlchemy implementation of the EventStore port."""

from dataclasses import asdict
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.events import DuplicateRegistrationError
from app.domain.models import Event, EventStatus, Registration
from app.infrastructure.orm import EventRow, RegistrationRow


def _event(row: EventRow) -> Event:
    return Event(
        id=row.id, title=row.title, description=row.description, location=row.location,
        starts_at=row.starts_at, ends_at=row.ends_at, contact_name=row.contact_name,
        contact_email=row.contact_email, capacity=row.capacity, is_public=row.is_public,
        status=EventStatus(row.status), created_at=row.created_at, updated_at=row.updated_at,
    )


def _event_values(event: Event) -> dict[str, object]:
    values = asdict(event)
    values["status"] = event.status.value
    return values


def _registration(row: RegistrationRow) -> Registration:
    return Registration(
        id=row.id, event_id=row.event_id, member_sub=row.member_sub, member_name=row.member_name,
        verified=row.verified, created_at=row.created_at, cancelled_at=row.cancelled_at,
    )


_ACTIVE = RegistrationRow.cancelled_at.is_(None)


class SqlEventStore:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # --- events ------------------------------------------------------------------------

    async def add_event(self, event: Event) -> None:
        self._session.add(EventRow(**_event_values(event)))

    async def save_event(self, event: Event) -> None:
        await self._session.merge(EventRow(**_event_values(event)))

    async def get_event(self, event_id: UUID, *, for_update: bool = False) -> Event | None:
        stmt = select(EventRow).where(EventRow.id == event_id)
        if for_update:
            stmt = stmt.with_for_update()  # SELECT ... FOR UPDATE: serialises registrations per event
        row = await self._session.scalar(stmt)
        return _event(row) if row else None

    async def list_events(
        self,
        *,
        public_only: bool,
        starts_from: datetime | None,
        starts_to: datetime | None,
        limit: int,
        offset: int,
    ) -> tuple[list[tuple[Event, int]], int]:
        conditions = []
        if public_only:
            conditions.append(EventRow.is_public.is_(True))
        if starts_from is not None:
            conditions.append(EventRow.ends_at >= starts_from)
        if starts_to is not None:
            conditions.append(EventRow.starts_at <= starts_to)
        total = await self._session.scalar(select(func.count()).select_from(EventRow).where(*conditions))
        counts = (
            select(RegistrationRow.event_id, func.count().label("active"))
            .where(_ACTIVE)
            .group_by(RegistrationRow.event_id)
            .subquery()
        )
        stmt = (
            select(EventRow, func.coalesce(counts.c.active, 0))
            .outerjoin(counts, counts.c.event_id == EventRow.id)
            .where(*conditions)
            .order_by(EventRow.starts_at, EventRow.id)
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(stmt)).all()
        return [(_event(row), int(active)) for row, active in rows], int(total or 0)

    async def count_active_registrations(self, event_id: UUID) -> int:
        stmt = select(func.count()).select_from(RegistrationRow).where(
            RegistrationRow.event_id == event_id, _ACTIVE
        )
        return int(await self._session.scalar(stmt) or 0)

    # --- registrations -----------------------------------------------------------------

    async def add_registration(self, registration: Registration) -> None:
        self._session.add(RegistrationRow(**asdict(registration)))
        try:
            await self._session.flush()
        except IntegrityError as exc:
            raise DuplicateRegistrationError() from exc

    async def save_registration(self, registration: Registration) -> None:
        await self._session.merge(RegistrationRow(**asdict(registration)))

    async def get_active_registration(self, event_id: UUID, member_sub: str) -> Registration | None:
        stmt = select(RegistrationRow).where(
            RegistrationRow.event_id == event_id, RegistrationRow.member_sub == member_sub, _ACTIVE
        )
        row = await self._session.scalar(stmt)
        return _registration(row) if row else None

    async def list_event_registrations(
        self, event_id: UUID, *, limit: int | None, offset: int
    ) -> tuple[list[Registration], int]:
        where = (RegistrationRow.event_id == event_id, _ACTIVE)
        total = await self._session.scalar(select(func.count()).select_from(RegistrationRow).where(*where))
        stmt = (
            select(RegistrationRow).where(*where)
            .order_by(RegistrationRow.created_at, RegistrationRow.id).offset(offset)
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await self._session.scalars(stmt)).all()
        return [_registration(r) for r in rows], int(total or 0)

    async def list_member_registrations(
        self, member_sub: str, *, limit: int, offset: int
    ) -> tuple[list[tuple[Registration, Event]], int]:
        where = (RegistrationRow.member_sub == member_sub, _ACTIVE)
        total = await self._session.scalar(select(func.count()).select_from(RegistrationRow).where(*where))
        stmt = (
            select(RegistrationRow, EventRow)
            .join(EventRow, EventRow.id == RegistrationRow.event_id)
            .where(*where)
            .order_by(EventRow.starts_at, RegistrationRow.id)
            .limit(limit)
            .offset(offset)
        )
        rows = (await self._session.execute(stmt)).all()
        return [(_registration(r), _event(e)) for r, e in rows], int(total or 0)

    async def list_unverified_registrations(self, limit: int) -> list[Registration]:
        stmt = (
            select(RegistrationRow)
            .where(RegistrationRow.verified.is_(False), _ACTIVE)
            .order_by(RegistrationRow.created_at)
            .limit(limit)
        )
        return [_registration(r) for r in (await self._session.scalars(stmt)).all()]

    async def commit(self) -> None:
        await self._session.commit()

    async def rollback(self) -> None:
        await self._session.rollback()
