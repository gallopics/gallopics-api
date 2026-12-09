import os
from contextlib import asynccontextmanager

import pytest
from PIL import Image

import scripts.regenerate_previews as regenerate
from app.models.enums import PhotographerStatus, PhotoStatus, PhotoVisibility
from app.models.event import Event
from app.models.photographer import Photo, Photographer
from app.storage.local import LocalStorageBackend
from tests.factories import make_event

OLD_PREVIEW = b"old-preview"
OLD_THUMBNAIL = b"old-thumbnail"


@pytest.fixture
def storage_dir(tmp_path, monkeypatch, db_session):
    storage_dir = tmp_path / "uploads"
    monkeypatch.setattr(regenerate, "get_storage_backend", lambda _settings: LocalStorageBackend(str(storage_dir)))

    @asynccontextmanager
    async def _session():
        yield db_session

    monkeypatch.setattr(regenerate, "async_session_factory", _session)
    return storage_dir


async def _seed(db_session, photographer_user, storage_dir, count=3, without_preview=1):
    photographer = Photographer(
        user_id=photographer_user.id,
        slug="anna",
        display_name="Anna Söderström",
        status=PhotographerStatus.APPROVED,
    )
    event = Event(**make_event(name="Preview Event"))
    db_session.add_all([photographer, event])
    await db_session.flush()

    photos = []
    for i in range(count + without_preview):
        original_key = f"originals/{event.id}/s/IMG_{i}.jpg"
        has_preview = i < count
        photo = Photo(
            event_id=event.id,
            photographer_id=photographer.id,
            storage_key_original=original_key,
            storage_key_preview=original_key.replace("originals/", "previews/") if has_preview else None,
            storage_key_thumbnail=original_key.replace("originals/", "thumbnails/") if has_preview else None,
            price=10000,
            status=PhotoStatus.READY,
            visibility=PhotoVisibility.PUBLISHED,
        )
        db_session.add(photo)
        original = storage_dir / original_key
        original.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (3000, 2000), (40, 90, 140)).save(original)
        if has_preview:
            preview = storage_dir / photo.storage_key_preview
            preview.parent.mkdir(parents=True, exist_ok=True)
            preview.write_bytes(OLD_PREVIEW)
            (storage_dir / photo.storage_key_thumbnail).parent.mkdir(parents=True, exist_ok=True)
            (storage_dir / photo.storage_key_thumbnail).write_bytes(OLD_THUMBNAIL)
            photos.append(photo)
    await db_session.flush()
    return sorted(photos, key=lambda p: str(p.id).replace("-", ""))


def _preview(storage_dir, photo):
    return (storage_dir / photo.storage_key_preview).read_bytes()


async def test_dry_run_counts_and_changes_nothing(db_session, photographer_user, storage_dir, capsys):
    photos = await _seed(db_session, photographer_user, storage_dir)

    assert await regenerate.run(["--dry-run"]) == 0

    out = capsys.readouterr().out
    assert "Would remake the thumbnail and preview of 3 photos" in out
    assert "Skipped: 1 photos have no preview or thumbnail" in out
    assert all(_preview(storage_dir, photo) == OLD_PREVIEW for photo in photos)


async def test_remakes_previews_in_steps_and_keeps_the_first_backup(
    db_session, photographer_user, storage_dir, tmp_path
):
    photos = await _seed(db_session, photographer_user, storage_dir)
    backup_dir = tmp_path / "backup"

    assert await regenerate.run(["--limit", "2", "--backup-dir", str(backup_dir)]) == 0

    for photo in photos[:2]:
        new_preview = storage_dir / photo.storage_key_preview
        with Image.open(new_preview) as image:
            assert image.format == "JPEG"
            assert image.size == (1200, 800)
        with Image.open(storage_dir / photo.storage_key_thumbnail) as image:
            assert image.size == (300, 200)
        assert (backup_dir / photo.storage_key_preview).read_bytes() == OLD_PREVIEW
        assert (backup_dir / photo.storage_key_thumbnail).read_bytes() == OLD_THUMBNAIL
    assert _preview(storage_dir, photos[2]) == OLD_PREVIEW
    assert (storage_dir / photos[2].storage_key_thumbnail).read_bytes() == OLD_THUMBNAIL

    # Go on after the second photo; running over the first ones again keeps their old backup
    assert await regenerate.run(["--after-id", str(photos[1].id), "--backup-dir", str(backup_dir)]) == 0
    assert _preview(storage_dir, photos[2]) != OLD_PREVIEW
    assert await regenerate.run(["--backup-dir", str(backup_dir)]) == 0
    assert all((backup_dir / photo.storage_key_preview).read_bytes() == OLD_PREVIEW for photo in photos)
    # Originals and the database stay as they were
    assert all(photo.status == PhotoStatus.READY for photo in photos)
    assert all(photo.storage_key_preview.startswith("previews/") for photo in photos)


async def test_only_the_chosen_event(db_session, photographer_user, storage_dir):
    photos = await _seed(db_session, photographer_user, storage_dir, count=1, without_preview=0)
    other_event = Event(**make_event(name="Other Event"))
    db_session.add(other_event)
    await db_session.flush()

    assert await regenerate.run(["--event-id", str(other_event.id)]) == 0
    assert _preview(storage_dir, photos[0]) == OLD_PREVIEW

    assert await regenerate.run(["--event-id", str(photos[0].event_id)]) == 0
    assert _preview(storage_dir, photos[0]) != OLD_PREVIEW


async def test_a_broken_photo_is_reported_and_the_rest_go_on(db_session, photographer_user, storage_dir, capsys):
    photos = await _seed(db_session, photographer_user, storage_dir, without_preview=0)
    (storage_dir / photos[0].storage_key_original).unlink()

    assert await regenerate.run([]) == 1

    out = capsys.readouterr().out
    assert f"FAILED {photos[0].id}" in out
    assert "Finished: 2 remade, 1 failed" in out
    assert _preview(storage_dir, photos[0]) == OLD_PREVIEW
    assert all(_preview(storage_dir, photo) != OLD_PREVIEW for photo in photos[1:])


async def test_a_backup_cut_off_halfway_is_not_kept(db_session, photographer_user, storage_dir, tmp_path, monkeypatch):
    photos = await _seed(db_session, photographer_user, storage_dir, count=1, without_preview=0)
    backup_dir = tmp_path / "backup"
    real_download = LocalStorageBackend.download_to_path

    async def disk_full_once(self, key, local_path):
        if str(backup_dir) in local_path:
            # Never written straight to the backup's own name: a kill mid-copy would leave it half done
            assert not local_path.endswith(key.replace("/", os.sep)) and not local_path.endswith(key)
        if str(backup_dir) in local_path and not getattr(disk_full_once, "failed", False):
            disk_full_once.failed = True
            with open(local_path, "wb") as partial:
                partial.write(OLD_THUMBNAIL[:3])
            raise OSError("No space left on device")
        await real_download(self, key, local_path)

    monkeypatch.setattr(LocalStorageBackend, "download_to_path", disk_full_once)

    assert await regenerate.run(["--backup-dir", str(backup_dir)]) == 1
    # Nothing was remade, and no half copy is left to pass as the backup next time
    assert _preview(storage_dir, photos[0]) == OLD_PREVIEW
    assert [p for p in backup_dir.rglob("*") if p.is_file()] == []

    assert await regenerate.run(["--backup-dir", str(backup_dir)]) == 0
    assert (backup_dir / photos[0].storage_key_thumbnail).read_bytes() == OLD_THUMBNAIL
    assert (backup_dir / photos[0].storage_key_preview).read_bytes() == OLD_PREVIEW
    assert _preview(storage_dir, photos[0]) != OLD_PREVIEW


async def test_only_the_given_photos(db_session, photographer_user, storage_dir, capsys):
    photos = await _seed(db_session, photographer_user, storage_dir, without_preview=0)

    assert await regenerate.run(["--photo-id", str(photos[0].id), "--photo-id", str(photos[2].id)]) == 0

    assert _preview(storage_dir, photos[0]) != OLD_PREVIEW
    assert _preview(storage_dir, photos[1]) == OLD_PREVIEW
    assert _preview(storage_dir, photos[2]) != OLD_PREVIEW


async def test_failed_photos_are_listed_as_a_retry_command(db_session, photographer_user, storage_dir, capsys):
    photos = await _seed(db_session, photographer_user, storage_dir, without_preview=0)
    (storage_dir / photos[1].storage_key_original).unlink()

    assert await regenerate.run([]) == 1

    assert f"Try the failed ones again with: --photo-id {photos[1].id}" in capsys.readouterr().out


async def test_reads_local_originals_in_place(db_session, photographer_user, storage_dir, monkeypatch):
    await _seed(db_session, photographer_user, storage_dir, count=2, without_preview=0)
    copied = []
    real_download = LocalStorageBackend.download_to_path

    async def spy(self, key, local_path):
        copied.append(key)
        await real_download(self, key, local_path)

    monkeypatch.setattr(LocalStorageBackend, "download_to_path", spy)

    assert await regenerate.run([]) == 0
    assert copied == []
