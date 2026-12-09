import os
import tempfile

import pytest

from app.storage.base import get_storage_backend
from app.storage.local import LocalStorageBackend


@pytest.fixture
def local_storage(tmp_path):
    return LocalStorageBackend(str(tmp_path))


async def test_local_upload_and_download(local_storage, tmp_path):
    # Create a source file
    src = tmp_path / "source.txt"
    src.write_text("hello world")

    await local_storage.upload_from_path(str(src), "test/file.txt", "text/plain")
    assert await local_storage.object_exists("test/file.txt")

    dst = str(tmp_path / "downloaded.txt")
    await local_storage.download_to_path("test/file.txt", dst)
    assert open(dst).read() == "hello world"


async def test_local_upload_replaces_an_existing_file_without_leftovers(local_storage, tmp_path):
    (tmp_path / "previews").mkdir()
    (tmp_path / "previews/photo.jpg").write_bytes(b"old preview")
    src = tmp_path / "new.jpg"
    src.write_bytes(b"new preview")

    await local_storage.upload_from_path(str(src), "previews/photo.jpg", "image/jpeg")

    assert (tmp_path / "previews/photo.jpg").read_bytes() == b"new preview"
    assert os.listdir(tmp_path / "previews") == ["photo.jpg"]


async def test_local_upload_failure_keeps_the_old_file(local_storage, tmp_path, monkeypatch):
    import app.storage.local as local_module

    (tmp_path / "previews").mkdir()
    (tmp_path / "previews/photo.jpg").write_bytes(b"old preview")
    src = tmp_path / "new.jpg"
    src.write_bytes(b"new preview")

    def broken_replace(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(local_module.os, "replace", broken_replace)
    with pytest.raises(OSError):
        await local_storage.upload_from_path(str(src), "previews/photo.jpg", "image/jpeg")

    assert (tmp_path / "previews/photo.jpg").read_bytes() == b"old preview"
    assert os.listdir(tmp_path / "previews") == ["photo.jpg"]


async def test_local_presigned_upload_url(local_storage):
    url = await local_storage.generate_presigned_upload_url("key.jpg", "image/jpeg")
    assert url.startswith("file://")


async def test_local_presigned_download_url(local_storage):
    url = await local_storage.generate_presigned_download_url("key.jpg")
    assert url.startswith("file://")


async def test_local_delete(local_storage, tmp_path):
    src = tmp_path / "to_delete.txt"
    src.write_text("delete me")
    await local_storage.upload_from_path(str(src), "deletable.txt", "text/plain")
    assert await local_storage.object_exists("deletable.txt")

    await local_storage.delete_object("deletable.txt")
    assert not await local_storage.object_exists("deletable.txt")


async def test_local_object_exists_false(local_storage):
    assert not await local_storage.object_exists("nonexistent.txt")


def test_factory_returns_local():
    class FakeSettings:
        storage_backend = "local"
        storage_local_path = "/tmp/test_storage"

    backend = get_storage_backend(FakeSettings())
    assert isinstance(backend, LocalStorageBackend)


def test_factory_returns_s3():
    from app.storage.s3 import S3StorageBackend

    class FakeSettings:
        storage_backend = "s3"
        storage_s3_bucket = "bucket"
        storage_s3_region = "eu-north-1"

    backend = get_storage_backend(FakeSettings())
    assert isinstance(backend, S3StorageBackend)


@pytest.mark.parametrize("key", ["../outside.jpg", "originals/e/s/../../../../outside.jpg", "/etc/passwd", ""])
async def test_local_keys_must_stay_inside_the_storage_folder(local_storage, tmp_path, key):
    src = tmp_path / "source.jpg"
    src.write_bytes(b"x")

    with pytest.raises(ValueError):
        await local_storage.upload_from_path(str(src), key, "image/jpeg")
    with pytest.raises(ValueError):
        local_storage.local_file_path(key)


async def test_local_upload_temp_name_does_not_grow_with_the_file_name(local_storage, tmp_path, monkeypatch):
    import app.storage.local as local_module

    src = tmp_path / "source.jpg"
    src.write_bytes(b"x")
    replaced = []
    real_replace = local_module.os.replace

    def spy_replace(source, target):
        replaced.append(os.path.basename(source))
        real_replace(source, target)

    monkeypatch.setattr(local_module.os, "replace", spy_replace)
    await local_storage.upload_from_path(str(src), f"previews/{'a' * 60}.jpg", "image/jpeg")

    # 255 bytes is the usual limit for one file name; a name near it must still get a temp file
    assert "aaa" not in replaced[0] and len(replaced[0]) < 50
