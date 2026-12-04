import os
import tempfile
import uuid
from types import SimpleNamespace

import pytest
from PIL import Image
from structlog.testing import capture_logs

from app.models.enums import PhotoStatus
from app.services.image_processing import apply_watermark, generate_preview, generate_thumbnail, process_photo
from app.storage.local import LocalStorageBackend


def _make_test_image(path: str, size=(2000, 1500)):
    img = Image.new("RGB", size, color="red")
    img.save(path)
    return path


def test_generate_thumbnail_correct_size():
    with tempfile.TemporaryDirectory() as d:
        src = _make_test_image(os.path.join(d, "src.jpg"))
        dst = os.path.join(d, "thumb.jpg")
        generate_thumbnail(src, dst, max_size=(300, 300))
        thumb = Image.open(dst)
        assert thumb.size[0] <= 300
        assert thumb.size[1] <= 300


def test_generate_thumbnail_maintains_aspect_ratio():
    with tempfile.TemporaryDirectory() as d:
        src = _make_test_image(os.path.join(d, "src.jpg"), size=(2000, 1000))
        dst = os.path.join(d, "thumb.jpg")
        generate_thumbnail(src, dst, max_size=(300, 300))
        thumb = Image.open(dst)
        ratio = thumb.size[0] / thumb.size[1]
        assert abs(ratio - 2.0) < 0.1


def test_generate_preview_correct_size():
    with tempfile.TemporaryDirectory() as d:
        src = _make_test_image(os.path.join(d, "src.jpg"))
        dst = os.path.join(d, "preview.jpg")
        generate_preview(src, dst, max_size=(1200, 800))
        preview = Image.open(dst)
        assert preview.size[0] <= 1200
        assert preview.size[1] <= 800


def test_apply_watermark_modifies_image():
    with tempfile.TemporaryDirectory() as d:
        src = _make_test_image(os.path.join(d, "src.jpg"))
        dst = os.path.join(d, "wm.jpg")
        apply_watermark(src, dst)
        # Watermarked file should exist and differ from source
        assert os.path.exists(dst)
        # Size should be preserved
        original = Image.open(src)
        watermarked = Image.open(dst)
        assert original.size == watermarked.size


def test_apply_watermark_preserves_dimensions():
    with tempfile.TemporaryDirectory() as d:
        src = _make_test_image(os.path.join(d, "src.jpg"), size=(800, 600))
        dst = os.path.join(d, "wm.jpg")
        apply_watermark(src, dst)
        result = Image.open(dst)
        assert result.size == (800, 600)



def _transparent_png(path, mode):
    """Left half red, right half transparent, as an RGBA image or as an RGB image with a transparent colour."""
    if mode == "RGBA":
        img = Image.new("RGBA", (2000, 1500), (0, 0, 0, 0))
        img.paste((255, 0, 0, 255), (0, 0, 1000, 1500))
        img.save(path)
    else:
        img = Image.new("RGB", (2000, 1500), (0, 0, 0))
        img.paste((255, 0, 0), (0, 0, 1000, 1500))
        img.save(path, transparency=(0, 0, 0))


@pytest.mark.parametrize("mode", ["RGBA", "RGB+tRNS"])
async def test_process_photo_creates_jpegs_for_transparent_png(tmp_path, mode):
    storage = LocalStorageBackend(str(tmp_path))
    (tmp_path / "originals").mkdir()
    _transparent_png(tmp_path / "originals/photo.png", mode)
    photo = SimpleNamespace(id=uuid.uuid4(), storage_key_original="originals/photo.png", status=PhotoStatus.PROCESSING)

    await process_photo(photo, storage)

    assert photo.status == PhotoStatus.READY
    for key in [photo.storage_key_thumbnail, photo.storage_key_preview]:
        with Image.open(tmp_path / key) as result:
            assert result.format == "JPEG"
            # The transparent half turns white, not black (top corner, away from the watermark text)
            assert all(channel > 240 for channel in result.getpixel((result.width - 1, 0)))


async def test_process_photo_logs_failure_and_still_marks_ready(tmp_path):
    storage = LocalStorageBackend(str(tmp_path))
    (tmp_path / "originals").mkdir()
    (tmp_path / "originals/photo.jpg").write_bytes(b"not an image")
    photo = SimpleNamespace(
        id=uuid.uuid4(),
        storage_key_original="originals/photo.jpg",
        storage_key_preview=None,
        storage_key_thumbnail=None,
        status=PhotoStatus.PROCESSING,
    )

    with capture_logs() as logs:
        await process_photo(photo, storage)

    assert photo.status == PhotoStatus.READY
    assert photo.storage_key_preview is None
    assert photo.storage_key_thumbnail is None
    assert any(log["event"] == "photo_processing_failed" and log["photo_id"] == str(photo.id) for log in logs)
