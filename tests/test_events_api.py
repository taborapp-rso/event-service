from datetime import UTC, datetime, timedelta

import httpx

from app.core.resilience import breaker_states
from app.main import run_reverification_once
from tests.conftest import ADMIN, ISSUER, MEMBER_URL, auth


def event_payload(**overrides):
    start = datetime.now(UTC) + timedelta(days=7)
    payload = {
        "title": "Izlet", "description": "Opis", "location": "Gora Oljka",
        "starts_at": start.isoformat(), "ends_at": (start + timedelta(hours=6)).isoformat(),
        "contact_name": "Ana Novak", "contact_email": "ana@example.com",
        "capacity": 10, "is_public": True,
    }
    payload.update(overrides)
    return payload


async def create_event(client, **overrides) -> dict:
    resp = await client.post("/api/events", json=event_payload(**overrides), headers=auth(**ADMIN))
    assert resp.status_code == 201, resp.text
    return resp.json()


def member_is(router, sub: str, status: str = "ACTIVE"):
    return router.get(f"{MEMBER_URL}/internal/members/{sub}/status").respond(
        json={"sub": sub, "status": status, "first_name": "Žiga", "last_name": "Čuš"}
    )


def member_service_down(router):
    return router.get(url__startswith=f"{MEMBER_URL}/internal/members/", name="member-down").mock(
        side_effect=httpx.ConnectError("connection refused")
    )


# --- events ------------------------------------------------------------------------------------


async def test_health(client):
    assert (await client.get("/health/live")).status_code == 200
    assert (await client.get("/health/ready")).status_code == 200


async def test_public_listing_hides_private_events(client):
    await create_event(client, title="Javni")
    await create_event(client, title="Interni", is_public=False)
    anonymous = (await client.get("/api/events")).json()
    assert [e["title"] for e in anonymous["items"]] == ["Javni"]
    assert anonymous["items"][0]["free_spots"] == 10
    member = (await client.get("/api/events", headers=auth())).json()
    assert member["total"] == 2


async def test_event_admin_operations(client):
    assert (await client.post("/api/events", json=event_payload(), headers=auth())).status_code == 403
    event = await create_event(client)
    bad = await client.put(
        f"/api/events/{event['id']}", json=event_payload(ends_at=event["starts_at"]), headers=auth(**ADMIN)
    )
    assert bad.status_code == 422
    new_start = datetime.now(UTC) + timedelta(days=20)
    moved = await client.post(
        f"/api/events/{event['id']}/reschedule",
        json={"starts_at": new_start.isoformat(), "ends_at": (new_start + timedelta(hours=2)).isoformat()},
        headers=auth(**ADMIN),
    )
    assert moved.status_code == 200
    cancelled = await client.post(f"/api/events/{event['id']}/cancel", headers=auth(**ADMIN))
    assert cancelled.json()["status"] == "CANCELLED"
    again = await client.post(f"/api/events/{event['id']}/cancel", headers=auth(**ADMIN))
    assert again.status_code == 409
    missing = await client.get("/api/events/00000000-0000-0000-0000-000000000000")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "event_not_found"


# --- registration: the key use case ----------------------------------------------------------------


async def test_registration_success(client, mock_http):
    event = await create_event(client)
    route = member_is(mock_http, "user-1")
    resp = await client.post(f"/api/events/{event['id']}/registrations", headers=auth())
    assert resp.status_code == 201
    body = resp.json()
    assert body["degraded"] is False and body["verified"] is True
    assert body["member_name"] == "Žiga Čuš"
    assert route.calls.last.request.headers["authorization"].startswith("Bearer ")
    assert "x-request-id" in route.calls.last.request.headers
    detail = (await client.get(f"/api/events/{event['id']}")).json()
    assert detail["registered_count"] == 1 and detail["free_spots"] == 9
    mine = (await client.get("/api/registrations/me", headers=auth())).json()
    assert mine["items"][0]["event"]["title"] == "Izlet"


async def test_registration_requires_clan_role(client):
    event = await create_event(client)
    resp = await client.post(f"/api/events/{event['id']}/registrations", headers=auth(roles=()))
    assert resp.status_code == 403


async def test_registration_rejected_when_member_not_active(client, mock_http):
    event = await create_event(client)
    member_is(mock_http, "user-1", "PENDING")
    resp = await client.post(f"/api/events/{event['id']}/registrations", headers=auth())
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "member_not_active"


async def test_duplicate_registration_conflicts(client, mock_http):
    event = await create_event(client)
    member_is(mock_http, "user-1")
    assert (await client.post(f"/api/events/{event['id']}/registrations", headers=auth())).status_code == 201
    resp = await client.post(f"/api/events/{event['id']}/registrations", headers=auth())
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "already_registered"


async def test_full_capacity_conflicts(client, mock_http):
    event = await create_event(client, capacity=1)
    member_is(mock_http, "user-1")
    member_is(mock_http, "user-2")
    assert (await client.post(f"/api/events/{event['id']}/registrations", headers=auth())).status_code == 201
    resp = await client.post(f"/api/events/{event['id']}/registrations", headers=auth(sub="user-2"))
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "event_full"


async def test_unregister_frees_the_spot_and_allows_new_registration(client, mock_http):
    event = await create_event(client, capacity=1)
    member_is(mock_http, "user-1")
    await client.post(f"/api/events/{event['id']}/registrations", headers=auth())
    assert (await client.delete(f"/api/events/{event['id']}/registrations/me", headers=auth())).status_code == 204
    assert (await client.delete(f"/api/events/{event['id']}/registrations/me", headers=auth())).status_code == 404
    assert (await client.post(f"/api/events/{event['id']}/registrations", headers=auth())).status_code == 201


async def test_cancelled_event_rejects_registration(client, mock_http):
    event = await create_event(client)
    member_is(mock_http, "user-1")
    await client.post(f"/api/events/{event['id']}/cancel", headers=auth(**ADMIN))
    resp = await client.post(f"/api/events/{event['id']}/registrations", headers=auth())
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "event_cancelled"


async def test_fallback_when_member_service_is_down(client, mock_http):
    event = await create_event(client)
    route = member_service_down(mock_http)
    resp = await client.post(f"/api/events/{event['id']}/registrations", headers=auth())
    assert resp.status_code == 201
    body = resp.json()
    assert body["degraded"] is True and body["verified"] is False
    assert body["member_name"] == "Žiga Čuš"  # taken from the token
    assert route.call_count == 2  # RETRY_ATTEMPTS


async def test_5xx_is_retried_and_falls_back(client, mock_http):
    event = await create_event(client)
    route = mock_http.get(f"{MEMBER_URL}/internal/members/user-1/status").respond(status_code=503)
    resp = await client.post(f"/api/events/{event['id']}/registrations", headers=auth())
    assert resp.status_code == 201 and resp.json()["degraded"] is True
    assert route.call_count == 2


async def test_circuit_breaker_opens_and_stops_calling(client, mock_http):
    event = await create_event(client, capacity=None)
    route = member_service_down(mock_http)
    for i in range(3):
        resp = await client.post(f"/api/events/{event['id']}/registrations", headers=auth(sub=f"user-{i}"))
        assert resp.status_code == 201 and resp.json()["degraded"] is True
    # CB_FAIL_MAX=3: the breaker opened on the third failed attempt, later requests do not call out.
    assert route.call_count == 3
    assert breaker_states()["member-service"] == "open"
    ready = await client.get("/health/ready")
    assert ready.status_code == 200  # readiness is not affected by other services
    assert ready.json()["circuit_breakers"]["member-service"] == "open"


async def test_reverification_after_recovery(client, mock_http):
    event = await create_event(client)
    member_service_down(mock_http)
    for sub in ("user-1", "user-2"):
        await client.post(f"/api/events/{event['id']}/registrations", headers=auth(sub=sub))
    # Member Service is back; the background job uses a service-account token.
    mock_http.pop("member-down")
    from app.infrastructure.member_client import get_member_directory
    get_member_directory.cache_clear()
    mock_http.post(f"{ISSUER}/protocol/openid-connect/token").respond(
        json={"access_token": "svc-token", "expires_in": 60}
    )
    member_is(mock_http, "user-1", "ACTIVE")
    member_is(mock_http, "user-2", "REJECTED")
    assert await run_reverification_once() == 2
    listing = (await client.get(f"/api/events/{event['id']}/registrations", headers=auth(**ADMIN))).json()
    assert [(r["member_sub"], r["verified"]) for r in listing["items"]] == [("user-1", True)]
    csv_resp = await client.get(f"/api/events/{event['id']}/registrations.csv", headers=auth(**ADMIN))
    assert "user-1" in csv_resp.text


async def test_registrations_feature_flag(client, mock_http):
    from app.api import routes

    event = await create_event(client)
    routes.flags.set("registrations_enabled", False)
    try:
        resp = await client.post(f"/api/events/{event['id']}/registrations", headers=auth())
        assert resp.status_code == 503
        assert resp.json()["error"]["code"] == "registrations_disabled"
    finally:
        routes.flags.set("registrations_enabled", True)
