import uuid

from app.models.enums import PhotographerStatus, PhotoStatus, PhotoVisibility, UserRole
from app.models.event import Event
from app.models.photographer import Photo, Photographer
from app.models.user import User
from tests.factories import make_event


async def _seed(db_session):
    """An event with one public photo, one photo without a preview, and another event's public photo."""
    user = User(clerk_user_id="clerk_cover_photographer", email="cover@test.com", role=UserRole.PHOTOGRAPHER)
    db_session.add(user)
    await db_session.flush()
    photographer = Photographer(
        user_id=user.id, slug="cover-photographer", display_name="Cover Photographer",
        status=PhotographerStatus.APPROVED,
    )
    event = Event(**make_event(name="Cover Event"))
    other_event = Event(**make_event(name="Other Event"))
    db_session.add_all([photographer, event, other_event])
    await db_session.flush()

    def photo(event_id, preview: bool, status=PhotoStatus.READY):
        return Photo(
            event_id=event_id, photographer_id=photographer.id,
            storage_key_original="originals/x.jpg",
            storage_key_preview="previews/x.jpg" if preview else None,
            price=10000, status=status, visibility=PhotoVisibility.PUBLISHED,
        )

    public = photo(event.id, preview=True)
    no_preview = photo(event.id, preview=False)
    elsewhere = photo(other_event.id, preview=True)
    db_session.add_all([public, no_preview, elsewhere])
    await db_session.flush()
    return event, public, no_preview, elsewhere


def _cover_url(photo) -> str:
    return f"/api/v1/photographer/photos/{photo.id}/preview"


async def _put_cover(async_client, headers, event, photo_id):
    return await async_client.put(
        f"/api/v1/admin/events/{event.id}/cover", json={"photo_id": photo_id}, headers=headers,
    )


async def _list_item(async_client, event) -> dict:
    response = await async_client.get("/api/v1/events")
    assert response.status_code == 200
    return next(item for item in response.json()["items"] if item["id"] == str(event.id))


async def _detail(async_client, event) -> dict:
    response = await async_client.get(f"/api/v1/events/{event.id}")
    assert response.status_code == 200
    return response.json()


async def test_events_have_no_cover_by_default(async_client, db_session):
    event, *_ = await _seed(db_session)

    assert (await _list_item(async_client, event))["cover_image"] is None
    assert (await _detail(async_client, event))["cover_image"] is None


async def test_admin_sets_cover_and_it_shows_in_list_and_detail(async_client, admin_auth_headers, db_session):
    event, public, *_ = await _seed(db_session)

    response = await _put_cover(async_client, admin_auth_headers, event, str(public.id))

    assert response.status_code == 200
    assert response.json()["cover_photo_id"] == str(public.id)
    assert response.json()["cover_image"] == _cover_url(public)
    assert (await _list_item(async_client, event))["cover_image"] == _cover_url(public)
    assert (await _detail(async_client, event))["cover_image"] == _cover_url(public)


async def test_admin_removes_cover_with_null(async_client, admin_auth_headers, db_session):
    event, public, *_ = await _seed(db_session)
    await _put_cover(async_client, admin_auth_headers, event, str(public.id))

    response = await _put_cover(async_client, admin_auth_headers, event, None)

    assert response.status_code == 200
    assert response.json()["cover_photo_id"] is None
    assert response.json()["cover_image"] is None
    assert (await _list_item(async_client, event))["cover_image"] is None
    assert (await _detail(async_client, event))["cover_image"] is None


async def test_cover_from_another_event_is_rejected(async_client, admin_auth_headers, db_session):
    event, _, _, elsewhere = await _seed(db_session)

    response = await _put_cover(async_client, admin_auth_headers, event, str(elsewhere.id))

    assert response.status_code == 400
    assert event.cover_photo_id is None


async def test_cover_that_is_not_public_is_rejected(async_client, admin_auth_headers, db_session):
    event, _, no_preview, _ = await _seed(db_session)

    response = await _put_cover(async_client, admin_auth_headers, event, str(no_preview.id))

    assert response.status_code == 400
    assert event.cover_photo_id is None


async def test_cover_needs_photo_id_key(async_client, admin_auth_headers, db_session):
    event, *_ = await _seed(db_session)

    response = await async_client.put(
        f"/api/v1/admin/events/{event.id}/cover", json={}, headers=admin_auth_headers,
    )

    assert response.status_code == 422


async def test_non_admin_cannot_set_cover(async_client, auth_headers, db_session):
    event, public, *_ = await _seed(db_session)

    response = await _put_cover(async_client, auth_headers, event, str(public.id))

    assert response.status_code == 403
    assert event.cover_photo_id is None


async def test_cover_is_hidden_when_photo_stops_being_public(async_client, admin_auth_headers, db_session):
    event, public, *_ = await _seed(db_session)
    await _put_cover(async_client, admin_auth_headers, event, str(public.id))

    public.status = PhotoStatus.FAILED
    await db_session.flush()

    assert (await _list_item(async_client, event))["cover_image"] is None
    assert (await _detail(async_client, event))["cover_image"] is None


async def test_cover_is_null_after_the_photo_is_deleted(async_client, admin_auth_headers, db_session):
    event, public, *_ = await _seed(db_session)
    await _put_cover(async_client, admin_auth_headers, event, str(public.id))

    await db_session.delete(public)
    await db_session.flush()

    assert (await _list_item(async_client, event))["cover_image"] is None
    assert (await _detail(async_client, event))["cover_image"] is None


async def test_cover_for_unknown_event_is_404(async_client, admin_auth_headers):
    response = await async_client.put(
        f"/api/v1/admin/events/{uuid.uuid4()}/cover", json={"photo_id": None}, headers=admin_auth_headers,
    )

    assert response.status_code == 404
