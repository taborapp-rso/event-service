"""Request and response schemas of the Event Service API."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.domain.models import Event, EventStatus, Registration

_EVENT_INPUT_EXAMPLE = {
    "title": "Jesenski izlet na Goro Oljko",
    "description": "Celodnevni izlet z orientacijo. S seboj malica in pohodni čevlji.",
    "location": "Gora Oljka",
    "starts_at": "2026-12-05T08:00:00Z",
    "ends_at": "2026-12-05T16:00:00Z",
    "contact_name": "Ana Novak",
    "contact_email": "ana.novak@example.com",
    "capacity": 30,
    "is_public": True,
}
_EVENT_EXAMPLE = {
    "id": "3d0f7f4e-6a0f-4a39-bd0f-5d1c4c3a9e01",
    **_EVENT_INPUT_EXAMPLE,
    "status": "SCHEDULED",
    "registered_count": 12,
    "free_spots": 18,
    "created_at": "2026-11-01T10:00:00Z",
    "updated_at": "2026-11-01T10:00:00Z",
}
_REGISTRATION_EXAMPLE = {
    "id": "a9b1f2b0-52b0-4f0c-8a55-b3c1a5f2d210",
    "event_id": "3d0f7f4e-6a0f-4a39-bd0f-5d1c4c3a9e01",
    "member_sub": "0b8f3c2e-9d1a-4c55-8a51-2f0c8f0f7a10",
    "member_name": "Žiga Čuš",
    "verified": True,
    "created_at": "2026-11-14T18:30:00Z",
    "cancelled_at": None,
}


class EventIn(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [_EVENT_INPUT_EXAMPLE]})

    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=10000)
    location: str = Field(min_length=1, max_length=200)
    starts_at: datetime
    ends_at: datetime
    contact_name: str = Field(min_length=1, max_length=200)
    contact_email: EmailStr
    capacity: int | None = Field(default=None, ge=1, description="Prazno pomeni neomejeno")
    is_public: bool = True


class RescheduleIn(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [{
        "starts_at": "2026-12-12T08:00:00Z", "ends_at": "2026-12-12T16:00:00Z"}]})

    starts_at: datetime
    ends_at: datetime


class EventOut(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [_EVENT_EXAMPLE]})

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
    registered_count: int
    free_spots: int | None = Field(description="Prosta mesta; null pri neomejeni kapaciteti")
    created_at: datetime
    updated_at: datetime

    @classmethod
    def build(cls, event: Event, active: int) -> "EventOut":
        return cls(**event.__dict__, registered_count=active, free_spots=event.free_spots(active))


class EventPage(BaseModel):
    items: list[EventOut]
    total: int = Field(examples=[1])
    limit: int = Field(examples=[50])
    offset: int = Field(examples=[0])


class RegistrationOut(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [_REGISTRATION_EXAMPLE]})

    id: UUID
    event_id: UUID
    member_sub: str
    member_name: str
    verified: bool
    created_at: datetime
    cancelled_at: datetime | None

    @classmethod
    def build(cls, registration: Registration) -> "RegistrationOut":
        return cls(**registration.__dict__)


class RegistrationCreated(RegistrationOut):
    model_config = ConfigDict(json_schema_extra={"examples": [
        {**_REGISTRATION_EXAMPLE, "degraded": False},
        {**_REGISTRATION_EXAMPLE, "verified": False, "degraded": True},
    ]})

    degraded: bool = Field(
        description="true, če Member Service ni bil dosegljiv in bo prijava preverjena naknadno"
    )


class RegistrationPage(BaseModel):
    items: list[RegistrationOut]
    total: int = Field(examples=[1])
    limit: int = Field(examples=[50])
    offset: int = Field(examples=[0])


class EventSummary(BaseModel):
    id: UUID
    title: str
    location: str
    starts_at: datetime
    ends_at: datetime
    status: EventStatus


class MyRegistrationOut(RegistrationOut):
    event: EventSummary


class MyRegistrationPage(BaseModel):
    items: list[MyRegistrationOut]
    total: int = Field(examples=[1])
    limit: int = Field(examples=[50])
    offset: int = Field(examples=[0])
