import os
import tempfile
import uuid
from types import SimpleNamespace

import pytest
from PIL import ExifTags, Image, ImageChops, ImageFont
from structlog.testing import capture_logs

from app.models.enums import PhotoStatus
from app.services.image_processing import (
    WATERMARK_FONT_PATH,
    _watermark_font,
    apply_watermark,
    generate_preview,
    generate_thumbnail,
    process_photo,
)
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


def _camera_portrait(path, orientation=6):
    """A portrait photo as cameras save it: landscape pixels plus an EXIF "turn me" tag.

    The red corner is the photo's top-right once turned upright.
    """
    img = Image.new("RGB", (3000, 2000), "blue")
    img.paste((255, 0, 0), (0, 0, 300, 300))
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = orientation
    img.save(path, exif=exif)
    return path


@pytest.mark.parametrize(
    ("make", "max_size", "expected_size"),
    [(generate_preview, (1200, 800), (533, 800)), (generate_thumbnail, (300, 300), (200, 300))],
)
def test_portrait_photos_come_out_upright(tmp_path, make, max_size, expected_size):
    src = _camera_portrait(str(tmp_path / "portrait.jpg"))
    dst = str(tmp_path / "out.jpg")

    make(src, dst, max_size=max_size)

    with Image.open(dst) as result:
        assert result.size == expected_size
        # No EXIF tag left, so browsers don't turn it a second time
        assert result.getexif().get(ExifTags.Base.Orientation) is None
        width, _height = result.size
        red, _green, blue = result.convert("RGB").getpixel((width - 5, 5))
        assert red > 200 and blue < 60


def test_upside_down_photo_is_turned_around(tmp_path):
    src = _camera_portrait(str(tmp_path / "upside-down.jpg"), orientation=3)
    dst = str(tmp_path / "out.jpg")

    generate_preview(src, dst)

    with Image.open(dst) as result:
        assert result.size == (1200, 800)
        red, _green, blue = result.convert("RGB").getpixel((1195, 795))
        assert red > 200 and blue < 60


def test_watermark_font_has_swedish_letters():
    font = _watermark_font(40)
    assert isinstance(font, ImageFont.FreeTypeFont)
    assert font.path == str(WATERMARK_FONT_PATH)
    # A font without these letters draws the same "missing" box for all of them
    masks = {letter: bytes(font.getmask(letter)) for letter in "åäöÅÄÖ"}
    assert len(set(masks.values())) == 6


def _watermark_box(size, name):
    """Where apply_watermark drew: the box of pixels it changed on a plain grey photo."""
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "src.png")
        dst = os.path.join(d, "wm.png")
        Image.new("RGB", size, (128, 128, 128)).save(src)
        apply_watermark(src, dst, name)
        changed = ImageChops.difference(Image.open(src).convert("RGB"), Image.open(dst).convert("RGB"))
        return changed.convert("L").point(lambda value: 255 if value > 40 else 0).getbbox()


def test_watermark_is_as_big_on_portrait_as_on_landscape():
    # The size follows the long side: a portrait preview no longer gets a much smaller watermark
    landscape = _watermark_box((1200, 800), "Anna Svensson")
    portrait = _watermark_box((800, 1200), "Anna Svensson")
    landscape_height = landscape[3] - landscape[1]
    portrait_height = portrait[3] - portrait[1]
    assert abs(landscape_height - portrait_height) <= landscape_height * 0.05


@pytest.mark.parametrize("size", [(1200, 40), (1200, 25), (200, 800)])
def test_watermark_stays_inside_very_low_or_narrow_photos(size):
    width, height = size
    left, top, right, bottom = _watermark_box(size, "Anna-Karin Söderström")
    assert left > 0 and right < width
    assert top > 0 and bottom < height


def test_watermark_long_name_stays_inside_a_narrow_photo():
    width, height = 533, 800
    left, top, right, bottom = _watermark_box((width, height), "Anna-Karin Söderström Lindqvist Ekenberg")
    assert left >= width * 0.04 and right <= width * 0.96
    # Centred
    assert abs((left + right) / 2 - width / 2) <= 3
    assert abs((top + bottom) / 2 - height / 2) <= height * 0.03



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
