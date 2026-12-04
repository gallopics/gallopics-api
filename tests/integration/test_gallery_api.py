import uuid

from sqlalchemy import select

from app.models.enums import (
    PhotographerStatus,
    PhotoStatus,
    PhotoTagType,
    PhotoVisibility,
    UserRole,
)
from app.models.event import Event
from app.models.photographer import Photo, Photographer, PhotoTag
from app.models.user import User
from tests.factories import make_event


async def _seed_gallery(db_session):
    """Create user, photographer, event, and some photos for gallery tests."""
    user = User(clerk_user_id="clerk_gallery_user", email="gallery@test.com", role=UserRole.PHOTOGRAPHER)
    db_session.add(user)
    await db_session.flush()

    photographer = Photographer(
        user_id=user.id,
        slug="test-photographer",
        display_name="Test Photographer",
        status=PhotographerStatus.APPROVED,
    )
    db_session.add(photographer)
    await db_session.flush()

    event = Event(**make_event(name="Gallery Event"))
    db_session.add(event)
    await db_session.flush()

    # Published + Ready photo
    p1 = Photo(
        event_id=event.id, photographer_id=photographer.id,
        storage_key_original="originals/photo1.jpg",
        storage_key_preview="previews/photo1.jpg",
        storage_key_thumbnail="thumbnails/photo1.jpg",
        price=10000, status=PhotoStatus.READY, visibility=PhotoVisibility.PUBLISHED,
    )
    # Draft ready photo (appears in public buyer gallery)
    p2 = Photo(
        event_id=event.id, photographer_id=photographer.id,
        storage_key_original="originals/photo2.jpg",
        storage_key_preview="previews/photo2.jpg",
        price=10000, status=PhotoStatus.READY, visibility=PhotoVisibility.DRAFT,
    )
    # Processing photo (should not appear)
    p3 = Photo(
        event_id=event.id, photographer_id=photographer.id,
        storage_key_original="originals/photo3.jpg",
        price=10000, status=PhotoStatus.PROCESSING, visibility=PhotoVisibility.PUBLISHED,
    )
    # Ready but processing failed, so there is no preview (should not appear)
    p4 = Photo(
        event_id=event.id, photographer_id=photographer.id,
        storage_key_original="originals/photo4.png",
        price=10000, status=PhotoStatus.READY, visibility=PhotoVisibility.PUBLISHED,
    )
    db_session.add_all([p1, p2, p3, p4])
    await db_session.flush()
    db_session.add(PhotoTag(photo_id=p4.id, type=PhotoTagType.RIDER, value="Anna Svensson"))

    # Add tags to p1
    tag1 = PhotoTag(photo_id=p1.id, type=PhotoTagType.RIDER, value="Anna Svensson")
    tag2 = PhotoTag(photo_id=p1.id, type=PhotoTagType.HORSE, value="Thunder")
    db_session.add_all([tag1, tag2])
    await db_session.flush()

    return event, p1, p2, p3


async def test_gallery_returns_ready_photos(async_client, db_session):
    event, p1, p2, p3 = await _seed_gallery(db_session)
    response = await async_client.get(f"/api/v1/events/{event.id}/gallery")
    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 2
    assert {item["id"] for item in data["items"]} == {str(p1.id), str(p2.id)}


async def test_gallery_empty_event(async_client, db_session):
    event = Event(**make_event(name="Empty Gallery Event"))
    db_session.add(event)
    await db_session.flush()

    response = await async_client.get(f"/api/v1/events/{event.id}/gallery")
    assert response.status_code == 200
    assert response.json()["total"] == 0


async def test_gallery_pagination(async_client, db_session):
    event, p1, _, _ = await _seed_gallery(db_session)
    response = await async_client.get(f"/api/v1/events/{event.id}/gallery?page=1&page_size=10")
    assert response.status_code == 200


async def test_gallery_filters_by_class_id(async_client, db_session):
    event, p1, _, _ = await _seed_gallery(db_session)
    other_class_id = uuid.uuid4()
    other_photo = Photo(
        event_id=event.id,
        class_id=other_class_id,
        class_section_id=other_class_id,
        photographer_id=p1.photographer_id,
        storage_key_original="originals/other-class.jpg",
        price=10000,
        status=PhotoStatus.READY,
        visibility=PhotoVisibility.PUBLISHED,
    )
    db_session.add(other_photo)
    await db_session.flush()

    class_id = uuid.uuid4()
    p1.class_id = class_id
    p1.class_section_id = class_id
    await db_session.flush()

    response = await async_client.get(
        f"/api/v1/events/{event.id}/gallery?class_id={class_id}"
    )

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 1
    assert data["items"][0]["id"] == str(p1.id)
    assert data["items"][0]["class_id"] == str(class_id)


async def test_gallery_filters_by_external_event_class_id(async_client, db_session):
    event, p1, _, _ = await _seed_gallery(db_session)
    p1.event_class_id = "1198540"
    p1.class_name = "D09 · Prix St-Georges · CDI1*"
    await db_session.flush()

    response = await async_client.get(
        f"/api/v1/events/{event.id}/gallery?class_id=1198540"
    )

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 1
    assert data["items"][0]["id"] == str(p1.id)
    assert data["items"][0]["event_class_id"] == "1198540"
    assert data["items"][0]["class_name"] == "D09 · Prix St-Georges · CDI1*"


async def test_search_by_rider(async_client, db_session):
    event, _, _, _ = await _seed_gallery(db_session)
    response = await async_client.get(f"/api/v1/events/{event.id}/gallery/search?q=Anna")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1


async def test_search_by_horse(async_client, db_session):
    event, _, _, _ = await _seed_gallery(db_session)
    response = await async_client.get(f"/api/v1/events/{event.id}/gallery/search?q=Thunder")
    assert response.status_code == 200
    assert len(response.json()) == 1


async def test_search_filters_by_class_id(async_client, db_session):
    event, p1, _, _ = await _seed_gallery(db_session)
    class_id = uuid.uuid4()
    p1.class_id = class_id
    p1.class_section_id = class_id
    await db_session.flush()

    response = await async_client.get(
        f"/api/v1/events/{event.id}/gallery/search?q=Anna&class_id={uuid.uuid4()}"
    )
    assert response.status_code == 200
    assert response.json() == []

    response = await async_client.get(
        f"/api/v1/events/{event.id}/gallery/search?q=Anna&class_id={class_id}"
    )
    assert response.status_code == 200
    assert len(response.json()) == 1


async def test_search_no_results(async_client, db_session):
    event, _, _, _ = await _seed_gallery(db_session)
    response = await async_client.get(f"/api/v1/events/{event.id}/gallery/search?q=Nonexistent")
    assert response.status_code == 200
    assert response.json() == []


async def test_photo_detail(async_client, db_session):
    event, p1, _, _ = await _seed_gallery(db_session)
    response = await async_client.get(f"/api/v1/photos/{p1.id}")
    assert response.status_code == 200
    assert response.json()["id"] == str(p1.id)


async def test_photo_detail_ready_draft_accessible(async_client, db_session):
    event, _, p2, _ = await _seed_gallery(db_session)
    response = await async_client.get(f"/api/v1/photos/{p2.id}")
    assert response.status_code == 200
    assert response.json()["id"] == str(p2.id)


async def test_photo_detail_hides_photo_without_preview(async_client, db_session):
    await _seed_gallery(db_session)
    no_preview = await db_session.scalar(select(Photo).where(Photo.storage_key_original == "originals/photo4.png"))
    response = await async_client.get(f"/api/v1/photos/{no_preview.id}")
    assert response.status_code == 404


async def test_photo_detail_not_found(async_client):
    response = await async_client.get(f"/api/v1/photos/{uuid.uuid4()}")
    assert response.status_code == 404
