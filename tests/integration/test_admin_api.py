import uuid

import httpx
import respx

from app.models.enums import OrderStatus, PhotographerStatus
from app.models.event import Event
from app.models.order import Order
from app.models.photographer import Photographer
from tests.factories import make_event


async def _seed_event(db_session, **overrides):
    data = make_event(**overrides)
    event = Event(**data)
    db_session.add(event)
    await db_session.flush()
    return event


async def test_admin_endpoints_require_auth(async_client):
    response = await async_client.get("/api/v1/admin/orders")
    assert response.status_code in (401, 422)


async def test_admin_endpoints_require_admin_role(async_client, auth_headers):
    response = await async_client.get("/api/v1/admin/orders", headers=auth_headers)
    assert response.status_code == 403


async def test_list_all_orders(async_client, admin_auth_headers, db_session, admin_user):
    order = Order(user_id=admin_user.id, amount=5000, currency="SEK", status=OrderStatus.PENDING)
    db_session.add(order)
    await db_session.flush()

    response = await async_client.get("/api/v1/admin/orders", headers=admin_auth_headers)
    assert response.status_code == 200
    assert response.json()["total"] >= 1


async def test_list_orders_filter_by_status(async_client, admin_auth_headers, db_session, admin_user):
    o1 = Order(user_id=admin_user.id, amount=1000, currency="SEK", status=OrderStatus.PENDING)
    o2 = Order(user_id=admin_user.id, amount=2000, currency="SEK", status=OrderStatus.CAPTURED)
    db_session.add_all([o1, o2])
    await db_session.flush()

    response = await async_client.get(
        "/api/v1/admin/orders?status=captured", headers=admin_auth_headers
    )
    data = response.json()
    assert all(o["status"] == "captured" for o in data["items"])


async def test_manual_match_success(async_client, admin_auth_headers, db_session):
    event = await _seed_event(db_session, name="Test Match Event")
    response = await async_client.post(
        f"/api/v1/admin/events/{event.id}/match",
        json={"equipe_id": "equipe-manual-1"},
        headers=admin_auth_headers,
    )
    assert response.status_code == 200
    assert response.json()["match_status"] == "manual"


async def test_manual_match_event_not_found(async_client, admin_auth_headers):
    response = await async_client.post(
        f"/api/v1/admin/events/{uuid.uuid4()}/match",
        json={"equipe_id": "eq-1"},
        headers=admin_auth_headers,
    )
    assert response.status_code == 404


async def test_unmatch_success(async_client, admin_auth_headers, db_session):
    event = await _seed_event(db_session, name="Matched Event")
    # First match it
    await async_client.post(
        f"/api/v1/admin/events/{event.id}/match",
        json={"equipe_id": "eq-2"},
        headers=admin_auth_headers,
    )
    # Then unmatch
    response = await async_client.post(
        f"/api/v1/admin/events/{event.id}/unmatch",
        headers=admin_auth_headers,
    )
    assert response.status_code == 200
    assert response.json()["match_status"] == "unmatched"


@respx.mock
async def test_import_equipe_show(async_client, admin_auth_headers):
    # The admin already has an email on file, so no Clerk API call is made
    respx.get("https://online.equipe.com/api/v1/meetings/79213/schedule").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 79213,
                "display_name": "Ängelholms Ryttarförening",
                "start_on": "2026-05-16",
                "end_on": "2026-05-17",
                "equipe_id": 91417,
                "tdb_id": "82848",
                "venue_country": "SWE",
                "discipline": "show_jumping",
            },
        )
    )

    response = await async_client.post(
        "/api/v1/admin/equipe/shows/79213/import",
        headers=admin_auth_headers,
    )

    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Ängelholms Ryttarförening"
    assert data["equipe_id"] == "91417"
    assert data["is_active_from_equipe"] is True
    assert data["created"] is True

    again = await async_client.post("/api/v1/admin/equipe/shows/79213/import", headers=admin_auth_headers)
    assert again.status_code == 200
    assert again.json()["id"] == data["id"]
    assert again.json()["created"] is False


async def test_reject_then_approve_photographer(async_client, admin_auth_headers, db_session, photographer_user):
    """pending → suspended (rejected) → approved, and the status filter follows."""
    photographer = Photographer(user_id=photographer_user.id, slug="review-me", display_name="Review Me")
    db_session.add(photographer)
    await db_session.flush()
    assert photographer.status == PhotographerStatus.PENDING

    url = f"/api/v1/admin/photographers/{photographer.id}"
    rejected = await async_client.patch(url, json={"status": "suspended"}, headers=admin_auth_headers)
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "suspended"

    listed = await async_client.get("/api/v1/admin/photographers?status=suspended", headers=admin_auth_headers)
    assert [p["slug"] for p in listed.json()] == ["review-me"]
    pending = await async_client.get("/api/v1/admin/photographers?status=pending", headers=admin_auth_headers)
    assert pending.json() == []

    approved = await async_client.patch(url, json={"status": "approved"}, headers=admin_auth_headers)
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    listed = await async_client.get("/api/v1/admin/photographers?status=approved", headers=admin_auth_headers)
    assert [p["slug"] for p in listed.json()] == ["review-me"]
