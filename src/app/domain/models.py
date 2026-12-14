"""Event domain entities and business rules."""

from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID

from app.domain.errors import ConflictError, RuleViolationError


class EventStatus(StrEnum):
    SCHEDULED = "SCHEDULED"
    CANCELLED = "CANCELLED"


def utcnow() -> datetime:
    return datetime.now(UTC)


def validate_period(starts_at: datetime, ends_at: datetime) -> None:
    if ends_at <= starts_at:
        raise RuleViolationError("Konec dogodka mora biti po začetku.", "invalid_period")


@dataclass
class Event:
    id: UUID
    title: str
    description: str
    location: str
    starts_at: datetime
    ends_at: datetime
    contact_name: str
    contact_email: str
    capacity: int | None
    is_public: bool
    status: EventStatus
    created_at: datetime
    updated_at: datetime

    def reschedule(self, starts_at: datetime, ends_at: datetime) -> None:
        if self.status == EventStatus.CANCELLED:
            raise ConflictError("Preklicanega dogodka ni mogoče prestaviti.", "event_cancelled")
        validate_period(starts_at, ends_at)
        self.starts_at = starts_at
        self.ends_at = ends_at
        self.updated_at = utcnow()

    def cancel(self) -> None:
        if self.status == EventStatus.CANCELLED:
            raise ConflictError("Dogodek je že preklican.", "event_cancelled")
        self.status = EventStatus.CANCELLED
        self.updated_at = utcnow()

    def ensure_open_for_registration(self, active_registrations: int, now: datetime) -> None:
        if self.status == EventStatus.CANCELLED:
            raise ConflictError("Dogodek je preklican.", "event_cancelled")
        if self.ends_at <= now:
            raise ConflictError("Dogodek se je že končal.", "event_finished")
        if self.capacity is not None and active_registrations >= self.capacity:
            raise ConflictError("Na dogodku ni več prostih mest.", "event_full")

    def free_spots(self, active_registrations: int) -> int | None:
        if self.capacity is None:
            return None
        return max(0, self.capacity - active_registrations)


@dataclass
class Registration:
    id: UUID
    event_id: UUID
    member_sub: str
    member_name: str
    verified: bool
    created_at: datetime
    cancelled_at: datetime | None = None


@dataclass
class MemberInfo:
    """What the Member Service tells us about a member."""

    sub: str
    status: str
    first_name: str
    last_name: str

    @property
    def is_active(self) -> bool:
        return self.status == "ACTIVE"

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}".strip()
