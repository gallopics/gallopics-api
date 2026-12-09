import uuid
from datetime import datetime, timedelta, timezone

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


async def test_gallery_filters_by_rider_or_horse_text(async_client, db_session):
    event, p1, _, _ = await _seed_gallery(db_session)
    url = f"/api/v1/events/{event.id}/gallery"

    # Any case, part of the name; the photo without a preview stays hidden
    for q in ("anna", "THUND"):
        data = (await async_client.get(url, params={"q": q})).json()
        assert data["total"] == 1
        assert [item["id"] for item in data["items"]] == [str(p1.id)]

    assert (await async_client.get(url, params={"q": "Nobody"})).json()["total"] == 0
    # Blank text filters nothing
    assert (await async_client.get(url, params={"q": "  "})).json()["total"] == 2


async def test_gallery_text_filter_treats_wildcards_literally(async_client, db_session):
    event, _, _, _ = await _seed_gallery(db_session)
    url = f"/api/v1/events/{event.id}/gallery"

    for q in ("%", "_", "Anna%"):
        assert (await async_client.get(url, params={"q": q})).json()["total"] == 0


async def test_gallery_filters_by_class_name(async_client, db_session):
    event, p1, p2, _ = await _seed_gallery(db_session)
    p1.class_name = "1 · Clear Round"
    p2.class_name = "2 · Två faser"
    await db_session.flush()
    url = f"/api/v1/events/{event.id}/gallery"

    data = (await async_client.get(url, params={"class_name": "2 · Två faser"})).json()
    assert data["total"] == 1
    assert data["items"][0]["id"] == str(p2.id)

    both = {"class_name": "1 · Clear Round", "q": "Anna"}
    assert (await async_client.get(url, params=both)).json()["total"] == 1
    other = {"class_name": "2 · Två faser", "q": "Anna"}
    assert (await async_client.get(url, params=other)).json()["total"] == 0


def _public_photo(event, photographer_id, name, created_at):
    return Photo(
        event_id=event.id, photographer_id=photographer_id,
        storage_key_original=f"originals/{name}.jpg",
        storage_key_preview=f"previews/{name}.jpg",
        price=10000, status=PhotoStatus.READY, visibility=PhotoVisibility.DRAFT,
        created_at=created_at,
    )


def _cursor(item):
    return {"before_created_at": item["created_at"], "before_id": item["id"]}


async def test_gallery_cursor_does_not_repeat_photos_after_upload(async_client, db_session):
    event, p1, p2, _ = await _seed_gallery(db_session)
    base = datetime(2026, 10, 11, 8, 0, tzinfo=timezone.utc)
    p1.created_at = base
    p2.created_at = base + timedelta(minutes=1)
    newer = [_public_photo(event, p1.photographer_id, f"n{i}", base + timedelta(minutes=2 + i)) for i in range(3)]
    db_session.add_all(newer)
    await db_session.flush()
    url = f"/api/v1/events/{event.id}/gallery"

    first = (await async_client.get(url, params={"page_size": 2})).json()["items"]
    assert [item["id"] for item in first] == [str(newer[2].id), str(newer[1].id)]

    # A photo is uploaded while the visitor scrolls
    db_session.add(_public_photo(event, p1.photographer_id, "late", base + timedelta(hours=1)))
    await db_session.flush()

    data = (await async_client.get(url, params={"page_size": 2, **_cursor(first[-1])})).json()
    assert [item["id"] for item in data["items"]] == [str(newer[0].id), str(p2.id)]
    assert data["total"] == 6


async def test_gallery_cursor_pages_through_tied_upload_times(async_client, db_session):
    event, p1, p2, _ = await _seed_gallery(db_session)
    same_time = datetime(2026, 10, 11, 8, 0, tzinfo=timezone.utc)
    p1.created_at = same_time
    p2.created_at = same_time
    db_session.add_all([_public_photo(event, p1.photographer_id, f"t{i}", same_time) for i in range(5)])
    await db_session.flush()
    url = f"/api/v1/events/{event.id}/gallery"

    seen, params = [], {"page_size": 3}
    for _ in range(5):
        items = (await async_client.get(url, params=params)).json()["items"]
        seen += [item["id"] for item in items]
        if len(items) < 3:
            break
        params = {"page_size": 3, **_cursor(items[-1])}

    # Same time: newest-first falls back to id, highest first
    tied = select(Photo.id).where(Photo.event_id == event.id, Photo.created_at == same_time)
    tied_ids = (await db_session.execute(tied)).scalars().all()
    assert seen == [str(i) for i in sorted(tied_ids, reverse=True)]


async def test_gallery_cursor_needs_both_parts(async_client, db_session):
    event, p1, _, _ = await _seed_gallery(db_session)
    response = await async_client.get(
        f"/api/v1/events/{event.id}/gallery", params={"before_id": str(p1.id)}
    )
    assert response.status_code == 400


async def test_gallery_summary(async_client, db_session):
    event, p1, p2, _ = await _seed_gallery(db_session)
    p1.class_name = "1 · Clear Round"
    p1.created_at = datetime(2026, 10, 11, 8, 0, tzinfo=timezone.utc)
    p2.class_name = "1 · Clear Round"
    # Newer photo of the same rider on another horse: the rider's partner
    p5 = Photo(
        event_id=event.id, photographer_id=p1.photographer_id,
        storage_key_original="originals/photo5.jpg",
        storage_key_preview="previews/photo5.jpg",
        price=10000, status=PhotoStatus.READY, visibility=PhotoVisibility.PUBLISHED,
        class_name="2 · Två faser",
        created_at=datetime(2026, 10, 11, 9, 0, tzinfo=timezone.utc),
    )
    db_session.add(p5)
    await db_session.flush()
    db_session.add_all([
        PhotoTag(photo_id=p5.id, type=PhotoTagType.RIDER, value="Anna Svensson"),
        PhotoTag(photo_id=p5.id, type=PhotoTagType.HORSE, value="Comet"),
        PhotoTag(photo_id=p5.id, type=PhotoTagType.START_NUMBER, value="12"),
    ])
    # The photo without a preview is not public: its horse is not listed
    hidden = (await db_session.execute(
        select(Photo).where(Photo.event_id == event.id, Photo.storage_key_preview.is_(None),
                            Photo.status == PhotoStatus.READY)
    )).scalar_one()
    db_session.add(PhotoTag(photo_id=hidden.id, type=PhotoTagType.HORSE, value="Ghost"))
    await db_session.flush()

    response = await async_client.get(f"/api/v1/events/{event.id}/gallery/summary")

    assert response.status_code == 200
    assert response.json() == {
        "total": 3,
        "riders": [{"name": "Anna Svensson", "partner": "Comet"}],
        "horses": [
            {"name": "Comet", "partner": "Anna Svensson"},
            {"name": "Thunder", "partner": "Anna Svensson"},
        ],
        "classes": [
            {"name": "1 · Clear Round", "count": 2},
            {"name": "2 · Två faser", "count": 1},
        ],
    }


async def test_gallery_summary_empty_event(async_client, db_session):
    event = Event(**make_event(name="Empty Summary Event"))
    db_session.add(event)
    await db_session.flush()

    response = await async_client.get(f"/api/v1/events/{event.id}/gallery/summary")

    assert response.status_code == 200
    assert response.json() == {"total": 0, "riders": [], "horses": [], "classes": []}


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
