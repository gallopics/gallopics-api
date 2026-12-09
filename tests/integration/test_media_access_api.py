import os
import uuid

import httpx

from app.models.enums import OrderStatus, PhotographerStatus, PhotoStatus, PhotoTagType, PhotoVisibility, UserRole
from app.models.event import Event
from app.models.order import Order
from app.models.photographer import Photo, Photographer, PhotoPurchase, PhotoTag
from app.models.user import User
from app.storage.local import LocalStorageBackend
from tests.factories import make_event, make_order, make_user

ORIGINAL_BYTES = b"original-unwatermarked"
PREVIEW_BYTES = b"preview-watermarked"
THUMBNAIL_BYTES = b"thumbnail-small"


def _write(storage_dir, key, data):
    path = storage_dir / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _use_storage(monkeypatch, storage_dir):
    import app.routers.gallery as gallery_router
    import app.routers.photographer as photographer_router

    monkeypatch.setattr(photographer_router, "_get_storage", lambda: LocalStorageBackend(str(storage_dir)))
    monkeypatch.setattr(gallery_router, "get_storage_backend", lambda _settings: LocalStorageBackend(str(storage_dir)))


async def _seed_photo(db_session, photographer_user, storage_dir, *, preview=True, thumbnail=True):
    photographer = Photographer(
        user_id=photographer_user.id,
        slug="media-photographer",
        display_name="Media Photographer",
        status=PhotographerStatus.APPROVED,
    )
    event = Event(**make_event(name="Media Event"))
    db_session.add_all([photographer, event])
    await db_session.flush()

    original_key = f"originals/{event.id}/session/IMG_0001.jpg"
    photo = Photo(
        event_id=event.id,
        photographer_id=photographer.id,
        storage_key_original=original_key,
        storage_key_preview=original_key.replace("originals/", "previews/") if preview else None,
        storage_key_thumbnail=original_key.replace("originals/", "thumbnails/") if thumbnail else None,
        price=10000,
        status=PhotoStatus.READY,
        visibility=PhotoVisibility.PUBLISHED,
    )
    db_session.add(photo)
    await db_session.flush()
    db_session.add(PhotoTag(photo_id=photo.id, type=PhotoTagType.RIDER, value="Anna Svensson"))
    await db_session.flush()

    _write(storage_dir, photo.storage_key_original, ORIGINAL_BYTES)
    if photo.storage_key_preview:
        _write(storage_dir, photo.storage_key_preview, PREVIEW_BYTES)
    if photo.storage_key_thumbnail:
        _write(storage_dir, photo.storage_key_thumbnail, THUMBNAIL_BYTES)
    return event, photo


async def _seed_purchase(db_session, photo, status):
    buyer = User(**make_user(email="buyer@example.com"))
    db_session.add(buyer)
    await db_session.flush()
    order = Order(**make_order(user_id=buyer.id, status=status))
    db_session.add(order)
    await db_session.flush()
    db_session.add(
        PhotoPurchase(order_id=order.id, user_id=buyer.id, photo_id=photo.id, quality="high", amount=5000)
    )
    await db_session.flush()
    return order


async def test_guest_cannot_fetch_upload_files_except_avatars(monkeypatch, tmp_path):
    import app.main as main
    from app.config import get_settings

    settings = get_settings().model_copy(update={"storage_local_path": str(tmp_path)})
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    app = main.create_app()

    _write(tmp_path, "originals/event/session/IMG_0001.jpg", ORIGINAL_BYTES)
    _write(tmp_path, "previews/event/session/IMG_0001.jpg", PREVIEW_BYTES)
    _write(tmp_path, "thumbnails/event/session/IMG_0001.jpg", THUMBNAIL_BYTES)
    _write(tmp_path, "avatars/user/avatar.png", b"avatar")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for path in [
            "/uploads/originals/event/session/IMG_0001.jpg",
            "/uploads/previews/event/session/IMG_0001.jpg",
            "/uploads/thumbnails/event/session/IMG_0001.jpg",
            "/uploads/avatars/%2e%2e/originals/event/session/IMG_0001.jpg",
        ]:
            for method in ["GET", "HEAD"]:
                response = await client.request(method, path)
                assert response.status_code == 404, f"{method} {path}"
                assert ORIGINAL_BYTES not in response.content

        avatar = await client.get("/uploads/avatars/user/avatar.png")
        assert avatar.status_code == 200
        assert avatar.content == b"avatar"


async def test_public_photo_responses_have_no_storage_keys(
    async_client, db_session, photographer_user, monkeypatch, tmp_path
):
    _use_storage(monkeypatch, tmp_path)
    event, photo = await _seed_photo(db_session, photographer_user, tmp_path)

    responses = [
        await async_client.get(f"/api/v1/events/{event.id}/gallery"),
        await async_client.get(f"/api/v1/events/{event.id}/gallery/search", params={"q": "Anna"}),
        await async_client.get(f"/api/v1/photos/{photo.id}"),
    ]
    for response in responses:
        assert response.status_code == 200
        assert "storage_key" not in response.text
        assert "originals/" not in response.text
        assert "IMG_0001" not in response.text

    detail = responses[-1].json()
    assert detail["preview_url"] == f"/api/v1/photographer/photos/{photo.id}/preview"
    assert detail["thumbnail_url"] == f"/api/v1/photographer/photos/{photo.id}/thumbnail"


async def test_own_photo_responses_show_file_name_without_path(
    async_client, db_session, photographer_user, photographer_auth_headers, monkeypatch, tmp_path
):
    _use_storage(monkeypatch, tmp_path)
    await _seed_photo(db_session, photographer_user, tmp_path)

    response = await async_client.get("/api/v1/photographer/photos", headers=photographer_auth_headers)

    assert response.status_code == 200
    assert response.json()["items"][0]["file_name"] == "IMG_0001.jpg"
    assert "storage_key" not in response.text
    assert "originals/" not in response.text


async def test_thumbnail_and_preview_serve_derivatives(
    async_client, db_session, photographer_user, monkeypatch, tmp_path
):
    _use_storage(monkeypatch, tmp_path)
    _event, photo = await _seed_photo(db_session, photographer_user, tmp_path)

    thumbnail = await async_client.get(f"/api/v1/photographer/photos/{photo.id}/thumbnail")
    preview = await async_client.get(f"/api/v1/photographer/photos/{photo.id}/preview")

    assert thumbnail.status_code == 200
    assert thumbnail.content == THUMBNAIL_BYTES
    assert preview.status_code == 200
    assert preview.content == PREVIEW_BYTES


async def test_thumbnail_falls_back_to_preview(async_client, db_session, photographer_user, monkeypatch, tmp_path):
    _use_storage(monkeypatch, tmp_path)
    _event, photo = await _seed_photo(db_session, photographer_user, tmp_path, thumbnail=False)

    response = await async_client.get(f"/api/v1/photographer/photos/{photo.id}/thumbnail")

    assert response.status_code == 200
    assert response.content == PREVIEW_BYTES


async def test_thumbnail_and_preview_never_serve_the_original(
    async_client, db_session, photographer_user, monkeypatch, tmp_path
):
    _use_storage(monkeypatch, tmp_path)
    _event, photo = await _seed_photo(db_session, photographer_user, tmp_path, preview=False, thumbnail=False)

    for route in ["thumbnail", "preview"]:
        response = await async_client.get(f"/api/v1/photographer/photos/{photo.id}/{route}")
        assert response.status_code == 404
        assert ORIGINAL_BYTES not in response.content


async def test_buyer_with_captured_purchase_downloads_original(
    async_client, db_session, photographer_user, monkeypatch, tmp_path
):
    _use_storage(monkeypatch, tmp_path)
    _event, photo = await _seed_photo(db_session, photographer_user, tmp_path)
    order = await _seed_purchase(db_session, photo, OrderStatus.CAPTURED)

    link = await async_client.post(f"/api/v1/photos/{photo.id}/download", json={"order_id": str(order.id)})
    assert link.status_code == 200

    download = await async_client.get(link.json()["url"])
    assert download.status_code == 200
    assert download.content == ORIGINAL_BYTES


async def test_uncaptured_purchase_cannot_download_original(
    async_client, db_session, photographer_user, monkeypatch, tmp_path
):
    _use_storage(monkeypatch, tmp_path)
    _event, photo = await _seed_photo(db_session, photographer_user, tmp_path)
    order = await _seed_purchase(db_session, photo, OrderStatus.PENDING)

    response = await async_client.get(f"/api/v1/photos/{photo.id}/download", params={"order_id": str(order.id)})

    assert response.status_code == 403
    assert ORIGINAL_BYTES not in response.content


# --- A photographer downloads their own original ---


async def test_owner_downloads_own_original_unchanged(
    async_client, db_session, photographer_user, photographer_auth_headers, monkeypatch, tmp_path
):
    _use_storage(monkeypatch, tmp_path)
    _event, photo = await _seed_photo(db_session, photographer_user, tmp_path)

    response = await async_client.get(
        f"/api/v1/photographer/photos/{photo.id}/original", headers=photographer_auth_headers
    )

    assert response.status_code == 200
    assert response.content == ORIGINAL_BYTES
    assert response.headers["content-disposition"] == 'attachment; filename="IMG_0001.jpg"'
    assert response.headers["cache-control"] == "private, no-store"


async def test_original_download_keeps_non_ascii_file_name(
    async_client, db_session, photographer_user, photographer_auth_headers, monkeypatch, tmp_path
):
    _use_storage(monkeypatch, tmp_path)
    event, photo = await _seed_photo(db_session, photographer_user, tmp_path)
    photo.storage_key_original = f"originals/{event.id}/session/Hästhopp 1.jpg"
    await db_session.flush()
    _write(tmp_path, photo.storage_key_original, ORIGINAL_BYTES)

    response = await async_client.get(
        f"/api/v1/photographer/photos/{photo.id}/original", headers=photographer_auth_headers
    )

    assert response.status_code == 200
    assert response.headers["content-disposition"] == "attachment; filename*=utf-8''H%C3%A4sthopp%201.jpg"


async def test_original_download_from_remote_storage_streams_a_temp_copy(
    async_client, db_session, photographer_user, photographer_auth_headers, monkeypatch, tmp_path
):
    """A backend without local files (S3): the temp copy is sent, then deleted."""
    import app.routers.photographer as photographer_router

    copies = []

    class RemoteLikeStorage(LocalStorageBackend):
        def local_file_path(self, key):
            return None

        async def download_to_path(self, key, local_path):
            copies.append(local_path)
            await super().download_to_path(key, local_path)

    storage_dir = tmp_path / "storage"
    monkeypatch.setattr(photographer_router, "_get_storage", lambda: RemoteLikeStorage(str(storage_dir)))
    _event, photo = await _seed_photo(db_session, photographer_user, storage_dir)

    response = await async_client.get(
        f"/api/v1/photographer/photos/{photo.id}/original", headers=photographer_auth_headers
    )

    assert response.status_code == 200
    assert response.content == ORIGINAL_BYTES
    assert len(copies) == 1
    assert not os.path.exists(os.path.dirname(copies[0]))


async def test_other_photographer_cannot_download_original(
    async_client, db_session, photographer_user, make_jwt, monkeypatch, tmp_path
):
    _use_storage(monkeypatch, tmp_path)
    _event, photo = await _seed_photo(db_session, photographer_user, tmp_path)
    other_user = User(
        **make_user(clerk_user_id="clerk_other_pg", email="other@example.com", role=UserRole.PHOTOGRAPHER)
    )
    db_session.add(other_user)
    await db_session.flush()
    db_session.add(
        Photographer(
            user_id=other_user.id,
            slug="other-photographer",
            display_name="Other Photographer",
            status=PhotographerStatus.APPROVED,
        )
    )
    await db_session.flush()
    headers = {"Authorization": f"Bearer {make_jwt({'sub': 'clerk_other_pg', 'email': 'other@example.com'})}"}

    response = await async_client.get(f"/api/v1/photographer/photos/{photo.id}/original", headers=headers)

    assert response.status_code == 403
    assert ORIGINAL_BYTES not in response.content


async def test_original_download_needs_sign_in(async_client, db_session, photographer_user, monkeypatch, tmp_path):
    _use_storage(monkeypatch, tmp_path)
    _event, photo = await _seed_photo(db_session, photographer_user, tmp_path)

    url = f"/api/v1/photographer/photos/{photo.id}/original"
    # Like every signed-in route here: no Authorization header is a 422, one that isn't a session a 401
    missing = await async_client.get(url)
    bad_token = await async_client.get(url, headers={"Authorization": "Basic bm90OnNpZ25lZGlu"})

    assert missing.status_code == 422
    assert bad_token.status_code == 401
    assert ORIGINAL_BYTES not in missing.content + bad_token.content


async def test_original_download_unknown_photo_is_not_found(
    async_client, db_session, photographer_user, photographer_auth_headers, monkeypatch, tmp_path
):
    _use_storage(monkeypatch, tmp_path)
    await _seed_photo(db_session, photographer_user, tmp_path)

    response = await async_client.get(
        f"/api/v1/photographer/photos/{uuid.uuid4()}/original", headers=photographer_auth_headers
    )

    assert response.status_code == 404


async def test_original_download_missing_file_is_not_found(
    async_client, db_session, photographer_user, photographer_auth_headers, monkeypatch, tmp_path
):
    _use_storage(monkeypatch, tmp_path)
    _event, photo = await _seed_photo(db_session, photographer_user, tmp_path)
    (tmp_path / photo.storage_key_original).unlink()

    response = await async_client.get(
        f"/api/v1/photographer/photos/{photo.id}/original", headers=photographer_auth_headers
    )

    assert response.status_code == 404
