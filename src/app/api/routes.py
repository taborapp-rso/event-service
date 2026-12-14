"""HTTP routes of the Event Service."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.schemas import (
    EventIn,
    EventOut,
    EventPage,
    EventSummary,
    MyRegistrationOut,
    MyRegistrationPage,
    RegistrationCreated,
    RegistrationOut,
    RegistrationPage,
    RescheduleIn,
)
from app.application.events import Caller, EventData, EventService, registrations_disabled
from app.core.errors import error_responses
from app.core.features import FeatureFlags
from app.core.security import CurrentUser, get_optional_user, require_role
from app.infrastructure.db import get_session
from app.infrastructure.member_client import MemberServiceClient, get_member_directory
from app.infrastructure.repositories import SqlEventStore

FEATURE_DEFAULTS = {"registrations_enabled": True}
flags = FeatureFlags("", FEATURE_DEFAULTS)  # replaced in main.create_app()


def get_flags() -> FeatureFlags:
    return flags


def get_event_service(
    session: AsyncSession = Depends(get_session),
    members: MemberServiceClient = Depends(get_member_directory),
) -> EventService:
    return EventService(SqlEventStore(session), members)


Service = Annotated[EventService, Depends(get_event_service)]
OptionalUser = Annotated[CurrentUser | None, Depends(get_optional_user)]
Clan = Annotated[CurrentUser, Depends(require_role("clan"))]
Admin = Annotated[CurrentUser, Depends(require_role("admin"))]
Limit = Annotated[int, Query(ge=1, le=200, description="Največje število zapisov")]
Offset = Annotated[int, Query(ge=0, description="Odmik od začetka seznama")]

events = APIRouter(prefix="/api/events", tags=["events"])
registrations = APIRouter(prefix="/api", tags=["registrations"])


def _sees_private(user: CurrentUser | None) -> bool:
    return user is not None and (user.has_role("clan") or user.has_role("admin"))


# --- events --------------------------------------------------------------------------------


@events.get(
    "",
    response_model=EventPage,
    summary="Seznam dogodkov",
    description=(
        "Javna končna točka. Neprijavljeni obiskovalci vidijo samo javne dogodke (`is_public`), člani "
        "in administratorji vse. Filtra `from` in `to` omejita časovno obdobje. Vsak dogodek vsebuje "
        "tudi število prostih mest (`free_spots`)."
    ),
    responses=error_responses(401, 422, e401="Poslan žeton ni veljaven."),
)
async def list_events(
    user: OptionalUser,
    service: Service,
    from_: Annotated[datetime | None, Query(alias="from", description="Dogodki, ki se končajo po tem času")] = None,
    to: Annotated[datetime | None, Query(description="Dogodki, ki se začnejo pred tem časom")] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> EventPage:
    items, total = await service.list_events(
        include_private=_sees_private(user), starts_from=from_, starts_to=to, limit=limit, offset=offset
    )
    return EventPage(items=[EventOut.build(e, n) for e, n in items], total=total, limit=limit, offset=offset)


@events.post(
    "",
    response_model=EventOut,
    status_code=201,
    summary="Ustvari dogodek",
    description="Ustvari nov dogodek s statusom `SCHEDULED`. Samo za administratorje.",
    responses=error_responses(401, 403, 422),
)
async def create_event(body: EventIn, _: Admin, service: Service) -> EventOut:
    event = await service.create_event(EventData(**body.model_dump()))
    return EventOut.build(event, 0)


@events.get(
    "/{event_id}",
    response_model=EventOut,
    summary="Podrobnosti dogodka",
    description="Vrne dogodek. Nejavni dogodki so neprijavljenim nevidni (404).",
    responses=error_responses(401, 404, e401="Poslan žeton ni veljaven."),
)
async def get_event(event_id: UUID, user: OptionalUser, service: Service) -> EventOut:
    event, active = await service.get_event(event_id, include_private=_sees_private(user))
    return EventOut.build(event, active)


@events.put(
    "/{event_id}",
    response_model=EventOut,
    summary="Uredi dogodek",
    description="Zamenja vse podatke dogodka. Kapaciteta ne sme biti manjša od števila prijavljenih.",
    responses=error_responses(401, 403, 404, 409, 422,
                              e409="Kapaciteta je manjša od števila že prijavljenih."),
)
async def update_event(event_id: UUID, body: EventIn, _: Admin, service: Service) -> EventOut:
    event, active = await service.update_event(event_id, EventData(**body.model_dump()))
    return EventOut.build(event, active)


@events.post(
    "/{event_id}/reschedule",
    response_model=EventOut,
    summary="Prestavi dogodek",
    description="Nastavi nov termin dogodka. Preklicanega dogodka ni mogoče prestaviti (409).",
    responses=error_responses(401, 403, 404, 409, 422),
)
async def reschedule_event(event_id: UUID, body: RescheduleIn, _: Admin, service: Service) -> EventOut:
    event, active = await service.reschedule_event(event_id, body.starts_at, body.ends_at)
    return EventOut.build(event, active)


@events.post(
    "/{event_id}/cancel",
    response_model=EventOut,
    summary="Prekliči dogodek",
    description="Nastavi status `CANCELLED`. Ponovni preklic vrne 409.",
    responses=error_responses(401, 403, 404, 409),
)
async def cancel_event(event_id: UUID, _: Admin, service: Service) -> EventOut:
    event, active = await service.cancel_event(event_id)
    return EventOut.build(event, active)


# --- registrations -------------------------------------------------------------------------


@events.post(
    "/{event_id}/registrations",
    response_model=RegistrationCreated,
    status_code=201,
    summary="Prijava na dogodek",
    description=(
        "Ključni primer uporabe. Storitev pri Member Service preveri, ali je član potrjen (`ACTIVE`); "
        "klic ima časovno omejitev, ponovne poskuse in circuit breaker. Če Member Service ni dosegljiv, "
        "se uporabi rezervni scenarij: zaupa se vlogi `clan` iz žetona, prijava se shrani z "
        "`verified=false`, odgovor pa vsebuje `degraded: true`. Podvojena prijava in polna kapaciteta "
        "vrneta 409."
    ),
    responses=error_responses(
        401, 403, 404, 409, 503,
        e403="Član ni potrjen (status ni ACTIVE) ali nima vloge clan.",
        e409="Že prijavljeni, dogodek je poln, preklican ali končan.",
        e503="Prijave so izklopljene z zastavico registrations_enabled.",
    ),
)
async def register(
    event_id: UUID, user: Clan, service: Service, feature_flags: FeatureFlags = Depends(get_flags)
) -> RegistrationCreated:
    if not feature_flags.is_enabled("registrations_enabled"):
        raise registrations_disabled()
    registration, degraded = await service.register(
        event_id, Caller(sub=user.sub, name=user.full_name, token=user.token, can_see_private=True)
    )
    return RegistrationCreated(**registration.__dict__, degraded=degraded)


@events.delete(
    "/{event_id}/registrations/me",
    status_code=204,
    summary="Odjava z dogodka",
    description="Prekliče aktivno prijavo prijavljenega člana.",
    responses=error_responses(401, 403, 404, e404="Na ta dogodek niste prijavljeni."),
)
async def unregister(event_id: UUID, user: Clan, service: Service) -> Response:
    await service.unregister(event_id, user.sub)
    return Response(status_code=204)


@events.get(
    "/{event_id}/registrations.csv",
    summary="Izvoz prijavljenih v CSV",
    description="Seznam aktivnih prijav na dogodek kot CSV (ločilo `;`, UTF-8 z BOM).",
    response_class=Response,
    responses={200: {"content": {"text/csv": {"example": "ime;sub;preverjeno;prijavljen\nŽiga Čuš;..."}}},
               **error_responses(401, 403, 404)},
)
async def event_registrations_csv(event_id: UUID, _: Admin, service: Service) -> Response:
    content = await service.event_registrations_csv(event_id)
    return Response(
        content=content.encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="prijave.csv"'},
    )


@events.get(
    "/{event_id}/registrations",
    response_model=RegistrationPage,
    summary="Seznam prijavljenih",
    description="Aktivne prijave na dogodek. Samo za administratorje.",
    responses=error_responses(401, 403, 404),
)
async def event_registrations(
    event_id: UUID, _: Admin, service: Service, limit: Limit = 50, offset: Offset = 0
) -> RegistrationPage:
    items, total = await service.event_registrations(event_id, limit=limit, offset=offset)
    return RegistrationPage(items=[RegistrationOut.build(r) for r in items], total=total,
                            limit=limit, offset=offset)


@registrations.get(
    "/registrations/me",
    response_model=MyRegistrationPage,
    summary="Moje prijave",
    description="Aktivne prijave prijavljenega člana skupaj s povzetkom dogodka.",
    responses=error_responses(401, 403),
)
async def my_registrations(user: Clan, service: Service, limit: Limit = 50, offset: Offset = 0) -> MyRegistrationPage:
    items, total = await service.my_registrations(user.sub, limit=limit, offset=offset)
    return MyRegistrationPage(
        items=[
            MyRegistrationOut(
                **r.__dict__,
                event=EventSummary(id=e.id, title=e.title, location=e.location, starts_at=e.starts_at,
                                   ends_at=e.ends_at, status=e.status),
            )
            for r, e in items
        ],
        total=total, limit=limit, offset=offset,
    )
