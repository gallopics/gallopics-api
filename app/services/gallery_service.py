import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import exists, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.exceptions import NotFoundError
from app.models.enums import PhotoTagType
from app.models.photographer import PUBLIC_PHOTO, Photo, PhotoTag
from app.storage.base import StorageBackend

NAME_TAG_TYPES = (PhotoTagType.RIDER, PhotoTagType.HORSE)


def _has_name_tag_like(text: str):
    """A rider or horse tag contains the text (any case); % and _ are literal."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return exists().where(
        PhotoTag.photo_id == Photo.id,
        PhotoTag.type.in_(NAME_TAG_TYPES),
        PhotoTag.value.ilike(f"%{escaped}%", escape="\\"),
    )


class GalleryService:
    def __init__(self, db: AsyncSession, storage: Optional[StorageBackend] = None):
        self.db = db
        self.storage = storage

    async def get_event_gallery(
        self,
        event_id: uuid.UUID,
        page: int = 1,
        page_size: int = 20,
        class_id: Optional[str] = None,
        class_name: Optional[str] = None,
        q: Optional[str] = None,
        before: Optional[tuple[datetime, uuid.UUID]] = None,
    ) -> tuple[list[Photo], int]:
        """Newest first. With `before` (the created_at and id of the last photo
        the client has), the photos after it; page is then not used. Unlike an
        offset, this does not repeat photos when new ones are uploaded while
        someone scrolls."""
        query = (
            select(Photo)
            .where(
                Photo.event_id == event_id,
                PUBLIC_PHOTO,
            )
            .options(selectinload(Photo.tags))
            .options(selectinload(Photo.photographer))
        )
        if class_id:
            try:
                class_uuid = uuid.UUID(class_id)
            except ValueError:
                query = query.where(
                    (Photo.event_class_id == class_id)
                    | (Photo.equipe_class_section_id == class_id)
                )
            else:
                query = query.where(
                    (Photo.class_id == class_uuid)
                    | (Photo.class_section_id == class_uuid)
                    | (Photo.event_class_id == class_id)
                    | (Photo.equipe_class_section_id == class_id)
                )
        if class_name:
            query = query.where(Photo.class_name == class_name)
        if q and q.strip():
            query = query.where(_has_name_tag_like(q))

        count_query = select(func.count()).select_from(query.subquery())
        total = (await self.db.execute(count_query)).scalar_one()

        # id breaks ties between photos uploaded in the same batch
        query = query.order_by(Photo.created_at.desc(), Photo.id.desc())
        if before:
            query = query.where(tuple_(Photo.created_at, Photo.id) < tuple_(*before))
        else:
            query = query.offset((page - 1) * page_size)
        query = query.limit(page_size)
        result = await self.db.execute(query)
        items = list(result.scalars().all())
        return items, total

    async def get_event_gallery_summary(self, event_id: uuid.UUID) -> dict:
        """Counts and names for an event's public gallery, so clients can show
        filters and totals without loading every photo."""
        public = (Photo.event_id == event_id, PUBLIC_PHOTO)

        total = (
            await self.db.execute(select(func.count()).select_from(Photo).where(*public))
        ).scalar_one()

        class_rows = await self.db.execute(
            select(Photo.class_name, func.count())
            .where(*public, Photo.class_name.is_not(None), Photo.class_name != "")
            .group_by(Photo.class_name)
            .order_by(Photo.class_name)
        )

        # Newest photo first, like the gallery: a name's partner comes from its newest photo
        tag_rows = await self.db.execute(
            select(PhotoTag.photo_id, PhotoTag.type, PhotoTag.value)
            .join(Photo, PhotoTag.photo_id == Photo.id)
            .where(*public, PhotoTag.type.in_(NAME_TAG_TYPES), PhotoTag.value != "")
            .order_by(Photo.created_at.desc(), Photo.id.desc())
        )
        names_by_photo: dict[uuid.UUID, dict[PhotoTagType, str]] = {}
        for photo_id, tag_type, value in tag_rows:
            names_by_photo.setdefault(photo_id, {}).setdefault(tag_type, value)

        rider_partner: dict[str, Optional[str]] = {}
        horse_partner: dict[str, Optional[str]] = {}
        for names in names_by_photo.values():
            rider = names.get(PhotoTagType.RIDER)
            horse = names.get(PhotoTagType.HORSE)
            if rider and rider not in rider_partner:
                rider_partner[rider] = horse
            if horse and horse not in horse_partner:
                horse_partner[horse] = rider

        return {
            "total": total,
            "riders": [{"name": n, "partner": rider_partner[n]} for n in sorted(rider_partner)],
            "horses": [{"name": n, "partner": horse_partner[n]} for n in sorted(horse_partner)],
            "classes": [{"name": name, "count": count} for name, count in class_rows],
        }

    async def search_event_gallery(
        self,
        event_id: uuid.UUID,
        query_str: str,
        tag_type: Optional[str] = None,
        class_id: Optional[str] = None,
    ) -> list[Photo]:
        query = (
            select(Photo)
            .join(PhotoTag, PhotoTag.photo_id == Photo.id)
            .where(
                Photo.event_id == event_id,
                PUBLIC_PHOTO,
                PhotoTag.value.ilike(f"%{query_str}%"),
            )
            .options(selectinload(Photo.tags))
            .options(selectinload(Photo.photographer))
        )
        if tag_type:
            query = query.where(PhotoTag.type == tag_type)
        if class_id:
            try:
                class_uuid = uuid.UUID(class_id)
            except ValueError:
                query = query.where(
                    (Photo.event_class_id == class_id)
                    | (Photo.equipe_class_section_id == class_id)
                )
            else:
                query = query.where(
                    (Photo.class_id == class_uuid)
                    | (Photo.class_section_id == class_uuid)
                    | (Photo.event_class_id == class_id)
                    | (Photo.equipe_class_section_id == class_id)
                )

        result = await self.db.execute(query)
        return list(result.scalars().unique().all())

    async def get_photo_detail(self, photo_id: uuid.UUID) -> Photo:
        result = await self.db.execute(
            select(Photo)
            .where(
                Photo.id == photo_id,
                PUBLIC_PHOTO,
            )
            .options(selectinload(Photo.tags), selectinload(Photo.photographer))
        )
        photo = result.scalar_one_or_none()
        if not photo:
            raise NotFoundError("Photo not found")
        return photo
