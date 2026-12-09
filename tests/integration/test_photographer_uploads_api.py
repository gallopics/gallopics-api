import uuid

from app.models.enums import OrderStatus, PhotographerStatus
from app.models.event import Event
from app.models.order import Order
from app.models.photographer import Photo, Photographer, PhotoPurchase
from app.storage.local import LocalStorageBackend
from tests.factories import make_event

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xff\xff?"
    b"\x00\x05\xfe\x02\xfeA\xe2!\xbc\x00\x00\x00\x00IEND\xaeB`\x82"
)


async def _seed_photographer(db_session, photographer_user):
    photographer = Photographer(
        user_id=photographer_user.id,
        slug="upload-photographer",
        display_name="Upload Photographer",
        status=PhotographerStatus.APPROVED,
    )
    db_session.add(photographer)
    await db_session.flush()
    return photographer


async def _seed_event(db_session, **overrides):
    event = Event(**make_event(**overrides))
    db_session.add(event)
    await db_session.flush()
    return event


async def test_upload_photos_accepts_multipart_payload(
    async_client,
    db_session,
    photographer_user,
    photographer_auth_headers,
    monkeypatch,
    tmp_path,
):
    import app.routers.photographer as photographer_router

    await _seed_photographer(db_session, photographer_user)
    event = await _seed_event(db_session, name="Uploadable Event")
    monkeypatch.setattr(
        photographer_router,
        "_get_storage",
        lambda: LocalStorageBackend(str(tmp_path / "uploads")),
    )

    response = await async_client.post(
        "/api/v1/photographer/uploads",
        headers=photographer_auth_headers,
        data={"event_id": str(event.id)},
        files={"files": ("test.png", PNG_1X1, "image/png")},
    )

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["event_id"] == str(event.id)
    assert data[0]["status"] == "ready"
    assert data[0]["tags"] == []


async def test_upload_photos_rejects_files_over_configured_size(
    async_client,
    db_session,
    photographer_user,
    photographer_auth_headers,
    monkeypatch,
    tmp_path,
):
    from types import SimpleNamespace

    import app.routers.photographer as photographer_router

    await _seed_photographer(db_session, photographer_user)
    event = await _seed_event(db_session, name="Oversized Upload Event")
    monkeypatch.setattr(
        photographer_router,
        "_get_storage",
        lambda: LocalStorageBackend(str(tmp_path / "uploads")),
    )
    monkeypatch.setattr(
        photographer_router,
        "get_settings",
        lambda: SimpleNamespace(max_upload_file_size_mb=0),
    )

    response = await async_client.post(
        "/api/v1/photographer/uploads",
        headers=photographer_auth_headers,
        data={"event_id": str(event.id)},
        files={"files": ("too-large.png", PNG_1X1, "image/png")},
    )

    assert response.status_code == 400
    assert "Maximum upload size is 0 MB" in response.json()["detail"]


async def test_upload_photos_stores_class_ids(
    async_client,
    db_session,
    photographer_user,
    photographer_auth_headers,
    monkeypatch,
    tmp_path,
):
    import app.routers.photographer as photographer_router

    await _seed_photographer(db_session, photographer_user)
    event = await _seed_event(db_session, name="Class Upload Event")
    class_id = uuid.uuid4()
    monkeypatch.setattr(
        photographer_router,
        "_get_storage",
        lambda: LocalStorageBackend(str(tmp_path / "uploads")),
    )

    response = await async_client.post(
        "/api/v1/photographer/uploads",
        headers=photographer_auth_headers,
        data={
            "event_id": str(event.id),
            "class_id": str(class_id),
            "class_section_id": str(class_id),
        },
        files={"files": ("test.png", PNG_1X1, "image/png")},
    )

    assert response.status_code == 200
    data = response.json()
    assert data[0]["class_id"] == str(class_id)
    assert data[0]["class_section_id"] == str(class_id)


async def test_upload_photos_stores_external_event_class_id(
    async_client,
    db_session,
    photographer_user,
    photographer_auth_headers,
    monkeypatch,
    tmp_path,
):
    import app.routers.photographer as photographer_router

    await _seed_photographer(db_session, photographer_user)
    event = await _seed_event(db_session, name="Equipe Class Upload Event")
    monkeypatch.setattr(
        photographer_router,
        "_get_storage",
        lambda: LocalStorageBackend(str(tmp_path / "uploads")),
    )

    response = await async_client.post(
        "/api/v1/photographer/uploads",
        headers=photographer_auth_headers,
        data={
            "event_id": str(event.id),
            "event_class_id": "1198540",
            "class_name": "D09 · Prix St-Georges · CDI1*",
        },
        files={"files": ("test.png", PNG_1X1, "image/png")},
    )

    assert response.status_code == 200
    data = response.json()
    assert data[0]["class_id"] is None
    assert data[0]["class_section_id"] is None
    assert data[0]["event_class_id"] == "1198540"
    assert data[0]["class_name"] == "D09 · Prix St-Georges · CDI1*"


async def test_upload_photos_matches_equipe_start_from_taken_at(
    async_client,
    db_session,
    photographer_user,
    photographer_auth_headers,
    monkeypatch,
    tmp_path,
):
    import app.routers.photographer as photographer_router

    class FakeEquipeClient:
        def __init__(self, base_url):
            self.base_url = base_url

        async def get_class_section(self, class_section_id):
            assert class_section_id == "1246005"
            return {
                "id": "1246005",
                "sec_per_start": 600,
                "starts": [
                    {
                        "id": 20834801,
                        "rider_id": 6404463,
                        "horse_id": 7796451,
                        "start_no": "2",
                        "start_at": "2026-06-03T11:10:00+00:00",
                        "rider_name": "Filippa Lagerqvist",
                        "horse_name": "Licor Dos Rios",
                    },
                ],
            }

        async def close(self):
            pass

    await _seed_photographer(db_session, photographer_user)
    event = await _seed_event(
        db_session,
        name="Equipe Matching Event",
        raw_equipe_payload={"id": 79851},
    )
    monkeypatch.setattr(
        photographer_router,
        "_get_storage",
        lambda: LocalStorageBackend(str(tmp_path / "uploads")),
    )
    monkeypatch.setattr(photographer_router, "EquipeClient", FakeEquipeClient)

    response = await async_client.post(
        "/api/v1/photographer/uploads",
        headers=photographer_auth_headers,
        data={
            "event_id": str(event.id),
            "equipe_class_section_id": "1246005",
            "taken_at": "2026-06-03T11:12:20+00:00",
        },
        files={"files": ("test.png", PNG_1X1, "image/png")},
    )

    assert response.status_code == 200
    data = response.json()
    tags = {(tag["type"], tag["value"]) for tag in data[0]["tags"]}
    assert ("rider", "Filippa Lagerqvist") in tags
    assert ("horse", "Licor Dos Rios") in tags
    assert ("start_number", "2") in tags
    assert data[0]["taken_at"] == "2026-06-03T11:12:20Z"
    assert data[0]["equipe_class_section_id"] == "1246005"
    assert data[0]["equipe_rider_id"] == "6404463"
    assert data[0]["equipe_horse_id"] == "7796451"
    assert data[0]["match_confidence"] == "high"
    assert data[0]["match_source"] == "equipe_time"


async def test_upload_photos_rejects_invalid_event_id(
    async_client,
    db_session,
    photographer_user,
    photographer_auth_headers,
    tmp_path,
    monkeypatch,
):
    import app.routers.photographer as photographer_router

    await _seed_photographer(db_session, photographer_user)
    monkeypatch.setattr(
        photographer_router,
        "_get_storage",
        lambda: LocalStorageBackend(str(tmp_path / "uploads")),
    )

    response = await async_client.post(
        "/api/v1/photographer/uploads",
        headers=photographer_auth_headers,
        data={"event_id": "not-a-uuid"},
        files={"files": ("test.png", PNG_1X1, "image/png")},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid event_id"


async def _upload_one_photo(async_client, db_session, photographer_user, headers, monkeypatch, storage_dir):
    import app.routers.photographer as photographer_router

    await _seed_photographer(db_session, photographer_user)
    event = await _seed_event(db_session, name="Delete Event")
    storage = LocalStorageBackend(str(storage_dir))
    monkeypatch.setattr(photographer_router, "_get_storage", lambda: storage)
    response = await async_client.post(
        "/api/v1/photographer/uploads",
        headers=headers,
        data={"event_id": str(event.id)},
        files={"files": ("test.png", PNG_1X1, "image/png")},
    )
    assert response.status_code == 200
    return response.json()[0]["id"]


async def test_delete_unsold_photo(
    async_client, db_session, photographer_user, photographer_auth_headers, monkeypatch, tmp_path
):
    photo_id = await _upload_one_photo(
        async_client, db_session, photographer_user, photographer_auth_headers, monkeypatch, tmp_path / "uploads"
    )

    response = await async_client.delete(f"/api/v1/photographer/photos/{photo_id}", headers=photographer_auth_headers)

    assert response.status_code == 204
    assert await db_session.get(Photo, uuid.UUID(photo_id)) is None


async def test_delete_sold_photo_is_refused(
    async_client, db_session, photographer_user, photographer_auth_headers, monkeypatch, tmp_path
):
    storage_dir = tmp_path / "uploads"
    photo_id = await _upload_one_photo(
        async_client, db_session, photographer_user, photographer_auth_headers, monkeypatch, storage_dir
    )
    order = Order(user_id=photographer_user.id, status=OrderStatus.CAPTURED, amount=49_900, currency="SEK")
    db_session.add(order)
    await db_session.flush()
    db_session.add(
        PhotoPurchase(
            order_id=order.id, user_id=photographer_user.id, photo_id=uuid.UUID(photo_id), quality="web", amount=49_900
        )
    )
    await db_session.flush()
    files_before = sorted(p.name for p in storage_dir.rglob("*") if p.is_file())

    response = await async_client.delete(f"/api/v1/photographer/photos/{photo_id}", headers=photographer_auth_headers)

    assert response.status_code == 409
    assert response.json()["detail"] == "This photo has been sold and can't be deleted"
    assert await db_session.get(Photo, uuid.UUID(photo_id)) is not None
    assert sorted(p.name for p in storage_dir.rglob("*") if p.is_file()) == files_before


async def test_upload_file_name_cannot_leave_the_event_folder(
    async_client,
    db_session,
    photographer_user,
    photographer_auth_headers,
    monkeypatch,
    tmp_path,
):
    import app.routers.photographer as photographer_router

    await _seed_photographer(db_session, photographer_user)
    event = await _seed_event(db_session, name="Uploadable Event")
    uploads = tmp_path / "uploads"
    monkeypatch.setattr(photographer_router, "_get_storage", lambda: LocalStorageBackend(str(uploads)))

    response = await async_client.post(
        "/api/v1/photographer/uploads",
        headers=photographer_auth_headers,
        data={"event_id": str(event.id)},
        files={"files": ("../../../../outside.png", PNG_1X1, "image/png")},
    )

    assert response.status_code == 200
    assert response.json()[0]["file_name"] == "outside.png"
    assert not (tmp_path / "outside.png").exists()
    assert [p.name for p in (uploads / "originals" / str(event.id)).rglob("*.png")] == ["outside.png"]
