import asyncio
import os
import tempfile
from functools import lru_cache
from pathlib import Path

import structlog
from PIL import ExifTags, Image, ImageDraw, ImageFont
from sqlalchemy import select

from app.models.enums import PhotoStatus
from app.models.photographer import Photographer
from app.storage.base import StorageBackend

BRAND_WATERMARK_TEXT = "GALLOPICS.COM"
DEFAULT_COPYRIGHT_NAME = "Gallopics"
# Inter SemiBold (SIL Open Font License, see Inter-LICENSE.txt next to it)
WATERMARK_FONT_PATH = Path(__file__).resolve().parent.parent / "assets" / "fonts" / "Inter-SemiBold.ttf"
WATERMARK_MIN_FONT_SIZE = 12
WATERMARK_TEXT_COLOR = (255, 255, 255, 255)
WATERMARK_OUTLINE_COLOR = (0, 0, 0, 110)

logger = structlog.get_logger()


# How to turn the stored pixels upright for each EXIF orientation (as cameras save portrait photos)
_EXIF_ORIENTATION_TRANSPOSE = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}
# These turn the photo a quarter, so width and height swap
_EXIF_ORIENTATIONS_SWAPPING_SIDES = {5, 6, 7, 8}


def _resized_upright(input_path: str, max_size: tuple) -> Image.Image:
    """The photo made to fit max_size as it is meant to be seen, i.e. turned by its EXIF orientation.

    The saved JPEG has no EXIF, so the pixels themselves must be upright. Resizing happens before
    turning (cheaper on a big original), so for a quarter turn it fits the swapped box.
    """
    img = Image.open(input_path)
    orientation = img.getexif().get(ExifTags.Base.Orientation, 1)
    box = (max_size[1], max_size[0]) if orientation in _EXIF_ORIENTATIONS_SWAPPING_SIDES else max_size
    if img.mode == "RGB" and "transparency" not in img.info:
        resized = img
    else:
        # JPEG output has no alpha channel: transparent areas become white
        rgba = img.convert("RGBA")
        resized = Image.alpha_composite(Image.new("RGBA", rgba.size, "white"), rgba).convert("RGB")
    resized.thumbnail(box, Image.Resampling.LANCZOS)
    transpose = _EXIF_ORIENTATION_TRANSPOSE.get(orientation)
    return resized.transpose(transpose) if transpose is not None else resized


def generate_thumbnail(input_path: str, output_path: str, max_size: tuple = (300, 300)) -> str:
    _resized_upright(input_path, max_size).save(output_path)
    return output_path


def generate_preview(input_path: str, output_path: str, max_size: tuple = (1200, 800)) -> str:
    _resized_upright(input_path, max_size).save(output_path)
    return output_path


async def _get_photographer_display_name(photo, db=None) -> str:
    loaded_photographer = getattr(photo, "__dict__", {}).get("photographer")
    if loaded_photographer and loaded_photographer.display_name:
        return loaded_photographer.display_name

    if db is None or not getattr(photo, "photographer_id", None):
        return DEFAULT_COPYRIGHT_NAME

    result = await db.execute(select(Photographer.display_name).where(Photographer.id == photo.photographer_id))
    return result.scalar_one_or_none() or DEFAULT_COPYRIGHT_NAME


@lru_cache(maxsize=64)
def _watermark_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    # Inter (the site's font) has å, ä and ö; Pillow's built-in font draws them as boxes
    try:
        return ImageFont.truetype(str(WATERMARK_FONT_PATH), size)
    except OSError:
        logger.warning("watermark_font_missing", path=str(WATERMARK_FONT_PATH))
        return ImageFont.load_default(size=size)


def _fitted_font(draw: ImageDraw.ImageDraw, text: str, size: int, max_width: int, stroke: int):
    """The font at this size, made smaller until the text fits max_width (long names, narrow photos)."""
    while True:
        font = _watermark_font(size)
        box = draw.textbbox((0, 0), text, font=font, stroke_width=stroke)
        if box[2] - box[0] <= max_width or size <= 1:
            return font, size, box
        size -= max(1, size // 20)


def _watermark_lines(draw: ImageDraw.ImageDraw, brand_size: int, copyright_text: str, max_width: int):
    """Both lines fitted to max_width, the name about half the brand's size and never bigger.

    Returns the lines (text, font, stroke, box), the gap between them and the block's height.
    """
    stroke = max(1, brand_size // 30)
    brand_font, brand_size, brand_box = _fitted_font(draw, BRAND_WATERMARK_TEXT, brand_size, max_width, stroke)
    name_size = min(brand_size, max(WATERMARK_MIN_FONT_SIZE, int(brand_size * 0.55)))
    name_font, _name_size, name_box = _fitted_font(draw, copyright_text, name_size, max_width, 1)
    lines = [(BRAND_WATERMARK_TEXT, brand_font, stroke, brand_box), (copyright_text, name_font, 1, name_box)]
    gap = max(2, brand_size // 4)
    block_height = sum(box[3] - box[1] for *_, box in lines) + gap
    return lines, gap, block_height


def apply_watermark(
    input_path: str,
    output_path: str,
    photographer_name: str = DEFAULT_COPYRIGHT_NAME,
) -> str:
    """GALLOPICS.COM in the centre, the photographer's name under it at about half that size.

    Sized from the photo's long side, so portrait and landscape previews get the same size,
    with a thin dark outline so the white text stays readable on a bright sky.
    """
    img = Image.open(input_path).convert("RGBA")
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    width, height = img.size
    max_width, max_height = int(width * 0.9), int(height * 0.9)

    brand_size = max(20, max(width, height) // 20)
    copyright_text = f"© {photographer_name or DEFAULT_COPYRIGHT_NAME}"
    lines, gap, total_height = _watermark_lines(draw, brand_size, copyright_text, max_width)
    while total_height > max_height and brand_size > 1:
        # A very low, wide photo: smaller, so both lines stay inside it
        brand_size = min(brand_size - 1, int(brand_size * max_height / total_height))
        lines, gap, total_height = _watermark_lines(draw, max(1, brand_size), copyright_text, max_width)

    y = (height - total_height) // 2
    for text, font, stroke, box in lines:
        x = (width - (box[2] - box[0])) // 2 - box[0]
        draw.text(
            (x, y - box[1]),
            text,
            font=font,
            fill=WATERMARK_TEXT_COLOR,
            stroke_width=stroke,
            stroke_fill=WATERMARK_OUTLINE_COLOR,
        )
        y += box[3] - box[1] + gap

    watermarked = Image.alpha_composite(img, overlay)
    watermarked.convert("RGB").save(output_path)
    return output_path


async def write_derivatives(
    original_path: str,
    workdir: str,
    storage: StorageBackend,
    *,
    thumbnail_key: str,
    preview_key: str,
    photographer_name: str,
) -> None:
    """Make the thumbnail and the public watermarked preview from the original file and store them."""
    thumbnail_path = os.path.join(workdir, "thumbnail.jpg")
    await asyncio.to_thread(generate_thumbnail, original_path, thumbnail_path)
    await storage.upload_from_path(thumbnail_path, thumbnail_key, "image/jpeg")

    preview_path = os.path.join(workdir, "preview.jpg")
    await asyncio.to_thread(generate_preview, original_path, preview_path)
    watermarked_path = os.path.join(workdir, "preview_wm.jpg")
    await asyncio.to_thread(apply_watermark, preview_path, watermarked_path, photographer_name)
    await storage.upload_from_path(watermarked_path, preview_key, "image/jpeg")


async def process_photo(photo, storage: StorageBackend, db=None):
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            original_path = os.path.join(tmpdir, "original")
            await storage.download_to_path(photo.storage_key_original, original_path)

            thumb_key = photo.storage_key_original.replace("originals/", "thumbnails/")
            preview_key = photo.storage_key_original.replace("originals/", "previews/")
            await write_derivatives(
                original_path,
                tmpdir,
                storage,
                thumbnail_key=thumb_key,
                preview_key=preview_key,
                photographer_name=await _get_photographer_display_name(photo, db),
            )

            photo.storage_key_thumbnail = thumb_key
            photo.storage_key_preview = preview_key
            photo.status = PhotoStatus.READY

            if db:
                await db.flush()
    except Exception:
        # If processing fails, mark as ready anyway; it has no public preview until reprocessed
        logger.exception("photo_processing_failed", photo_id=str(photo.id))
        photo.status = PhotoStatus.READY
        if db:
            await db.flush()
