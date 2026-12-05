from typing import Optional

from pydantic import BaseModel


class GalleryNameOption(BaseModel):
    name: str
    # The horse on the rider's newest photo, or the rider on the horse's
    partner: Optional[str] = None


class GalleryClassCount(BaseModel):
    name: str
    count: int


class GallerySummaryResponse(BaseModel):
    """An event's public gallery at a glance: totals and filter options."""

    total: int
    riders: list[GalleryNameOption]
    horses: list[GalleryNameOption]
    classes: list[GalleryClassCount]
