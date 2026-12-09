import json
import uuid
from datetime import datetime
from typing import Optional

import redis.asyncio as aioredis
from fastapi import UploadFile
from slugify import slugify
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.exceptions import BadRequestError, ConflictError, ForbiddenError, NotFoundError
from app.models.enums import (
    PhotographerStatus,
    PhotoStatus,
    PhotoTagType,
    PhotoVisibility,
    UserRole,
)
from app.models.event import Event
from app.models.photographer import (
    Photo,
    PhotoFolder,
    Photographer,
    PhotographerEventBooking,
    PhotoPurchase,
    PhotoTag,
)
from app.models.user import User
from app.storage.base import StorageBackend
from app.services.download_service import download_cache_keys

UPLOAD_SESSION_KEY = "upload_session:{session_id}"
UPLOAD_SESSION_TTL = 3600  # 1 hour
# Leaves room under the usual 255-byte file name limit
MAX_UPLOAD_FILE_NAME_BYTES = 200


def upload_file_name(raw: Optional[str]) -> str:
    """The uploaded file's own name, safe as one part of a storage key.

    The name comes from the client: folders ("../", "a\\b") are dropped so it can't
    point outside the event's folder, and it is shortened to fit the file system.
    """
    name = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if ch.isprintable()).strip()
    if name in {"", ".", ".."}:
        name = "photo.jpg"
    if len(name.encode()) > MAX_UPLOAD_FILE_NAME_BYTES:
        stem, dot, extension = name.rpartition(".")
        if not dot or len(extension) > 10:
            stem, dot, extension = name, "", ""
        room = MAX_UPLOAD_FILE_NAME_BYTES - len(f"{dot}{extension}".encode())
        name = stem.encode()[:room].decode(errors="ignore") + dot + extension
    return name


def original_storage_key(event_id, session_id: str, file_name: Optional[str]) -> str:
    return f"originals/{event_id}/{session_id}/{upload_file_name(file_name)}"


class PhotographerService:
    def __init__(
        self,
        db: AsyncSession,
        storage: Optional[StorageBackend] = None,
        redis: Optional[aioredis.Redis] = None,
    ):
        self.db = db
        self.storage = storage
        self.redis = redis

    async def get_photographer_for_user(self, user_id: uuid.UUID) -> Photographer:
        result = await self.db.execute(
            select(Photographer).where(Photographer.user_id == user_id)
        )
        photographer = result.scalar_one_or_none()
        if not photographer:
            raise NotFoundError("Photographer profile not found")
        return photographer

    async def get_public_photographer(self, slug_or_id: str) -> Photographer:
        photographer = None
        try:
            photographer_id = uuid.UUID(slug_or_id)
        except ValueError:
            photographer_id = None

        if photographer_id:
            photographer = await self.db.get(Photographer, photographer_id)
        if not photographer:
            result = await self.db.execute(
                select(Photographer).where(Photographer.slug == slug_or_id)
            )
            photographer = result.scalar_one_or_none()
        # Pending and rejected photographers have no public profile
        if not photographer or photographer.status != PhotographerStatus.APPROVED:
            raise NotFoundError("Photographer profile not found")
        return photographer

    async def list_booked_events(self, photographer_id: uuid.UUID) -> list[Event]:
        result = await self.db.execute(
            select(Event)
            .join(PhotographerEventBooking, PhotographerEventBooking.event_id == Event.id)
            .where(PhotographerEventBooking.photographer_id == photographer_id)
            .order_by(Event.start_date.desc())
        )
        return list(result.scalars().all())

    async def book_event(self, photographer_id: uuid.UUID, event_id: uuid.UUID) -> Event:
        event = await self.db.get(Event, event_id)
        if not event:
            raise NotFoundError("Event not found")

        result = await self.db.execute(
            select(PhotographerEventBooking).where(
                PhotographerEventBooking.photographer_id == photographer_id,
                PhotographerEventBooking.event_id == event_id,
            )
        )
        booking = result.scalar_one_or_none()
        if not booking:
            self.db.add(
                PhotographerEventBooking(
                    photographer_id=photographer_id,
                    event_id=event_id,
                )
            )
            await self.db.flush()
        return event

    async def cancel_event_booking(self, photographer_id: uuid.UUID, event_id: uuid.UUID) -> None:
        result = await self.db.execute(
            select(PhotographerEventBooking).where(
                PhotographerEventBooking.photographer_id == photographer_id,
                PhotographerEventBooking.event_id == event_id,
            )
        )
        booking = result.scalar_one_or_none()
        if not booking:
            raise NotFoundError("Event booking not found")
        await self.db.delete(booking)
        await self.db.flush()

    async def update_highlights(self, photographer: Photographer, photo_ids: list[str]) -> Photographer:
        if len(photo_ids) > 10:
            raise BadRequestError("Maximum 10 highlights allowed")

        parsed_photo_ids = []
        for photo_id in photo_ids:
            try:
                parsed_photo_ids.append(uuid.UUID(photo_id))
            except ValueError as exc:
                raise BadRequestError("Invalid photo_id") from exc

        if parsed_photo_ids:
            result = await self.db.execute(
                select(Photo.id).where(
                    Photo.id.in_(parsed_photo_ids),
                    Photo.photographer_id == photographer.id,
                )
            )
            found_photo_ids = {str(photo_id) for photo_id in result.scalars().all()}
            missing_photo_ids = [photo_id for photo_id in photo_ids if photo_id not in found_photo_ids]
            if missing_photo_ids:
                raise BadRequestError("One or more highlight photos do not belong to this photographer")

        photographer.highlights = photo_ids
        await self.db.flush()
        return photographer

    async def upsert_profile(self, user: User, data: dict) -> Photographer:
        display_name = data["display_name"].strip()
        requested_slug = data.get("slug") or display_name
        profile_slug = slugify(requested_slug) or slugify(display_name)
        if not profile_slug:
            raise ConflictError("Photographer slug could not be generated")

        result = await self.db.execute(
            select(Photographer).where(Photographer.user_id == user.id)
        )
        photographer = result.scalar_one_or_none()

        slug_owner_result = await self.db.execute(
            select(Photographer).where(Photographer.slug == profile_slug)
        )
        slug_owner = slug_owner_result.scalar_one_or_none()
        if slug_owner and (not photographer or slug_owner.id != photographer.id):
            raise ConflictError("Photographer slug is already in use")

        if not photographer:
            photographer = Photographer(
                user_id=user.id,
                slug=profile_slug,
                display_name=display_name,
                status=PhotographerStatus.PENDING,
            )
            self.db.add(photographer)

        photographer.slug = profile_slug
        photographer.display_name = display_name
        photographer.city = data.get("city")
        photographer.country = data.get("country")
        photographer.avatar_url = data.get("avatar_url")
        photographer.phone = data.get("phone")
        if data.get("is_available_to_hire") is not None:
            photographer.is_available_to_hire = data["is_available_to_hire"]
        user.role = UserRole.PHOTOGRAPHER

        await self.db.flush()
        await self.db.refresh(photographer)
        return photographer

    async def upload_avatar(self, user: User, file: UploadFile) -> Photographer:
        if not file.content_type or not file.content_type.startswith("image/"):
            raise BadRequestError("Avatar must be an image file")

        extension = {
            "image/jpeg": "jpg",
            "image/png": "png",
            "image/webp": "webp",
            "image/gif": "gif",
        }.get(file.content_type, "jpg")
        storage_key = f"avatars/{user.id}/{uuid.uuid4()}.{extension}"

        result = await self.db.execute(
            select(Photographer).where(Photographer.user_id == user.id)
        )
        photographer = result.scalar_one_or_none()
        if not photographer:
            raise NotFoundError("Photographer profile not found")

        if not self.storage:
            raise BadRequestError("Storage backend not configured")

        target_path = await self.storage.write_upload_file(file, storage_key)
        photographer.avatar_url = f"/uploads/{target_path}"
        await self.db.flush()
        await self.db.refresh(photographer)
        return photographer

    async def create_upload_session(
        self,
        photographer_id: uuid.UUID,
        event_id: uuid.UUID,
        files: list[dict],
        class_id: Optional[uuid.UUID] = None,
        class_section_id: Optional[uuid.UUID] = None,
        event_class_id: Optional[str] = None,
        equipe_class_section_id: Optional[str] = None,
        class_name: Optional[str] = None,
        taken_at: Optional[datetime] = None,
    ) -> dict:
        session_id = str(uuid.uuid4())
        uploads = []
        for f in files:
            storage_key = original_storage_key(event_id, session_id, f["filename"])
            if not self.storage:
                raise NotFoundError("Storage backend not configured")
            upload_url = await self.storage.generate_presigned_upload_url(storage_key, f["content_type"])
            uploads.append({
                "filename": f["filename"],
                "upload_url": upload_url,
                "storage_key": storage_key,
            })

        # Persist session data in Redis for later retrieval by complete_upload
        session_data = {
            "photographer_id": str(photographer_id),
            "event_id": str(event_id),
            "class_id": str(class_id) if class_id else None,
            "class_section_id": str(class_section_id) if class_section_id else None,
            "event_class_id": event_class_id,
            "equipe_class_section_id": equipe_class_section_id,
            "class_name": class_name,
            "taken_at": taken_at.isoformat() if taken_at else None,
            "storage_keys": [u["storage_key"] for u in uploads],
            "filenames": [u["filename"] for u in uploads],
        }
        if self.redis:
            await self.redis.set(
                UPLOAD_SESSION_KEY.format(session_id=session_id),
                json.dumps(session_data, default=str),
                ex=UPLOAD_SESSION_TTL,
            )

        return {"session_id": session_id, "uploads": uploads}

    async def get_upload_session(self, session_id: str) -> dict:
        """Retrieve a persisted upload session from Redis."""
        if not self.redis:
            raise BadRequestError("Redis is not configured")
        raw = await self.redis.get(UPLOAD_SESSION_KEY.format(session_id=session_id))
        if raw is None:
            raise NotFoundError("Upload session not found or expired")
        return json.loads(raw)

    async def complete_upload(
        self,
        session_id: str,
        photographer_id: uuid.UUID,
        event_id: uuid.UUID,
        storage_keys: list[str],
        class_id: Optional[uuid.UUID] = None,
        class_section_id: Optional[uuid.UUID] = None,
        event_class_id: Optional[str] = None,
        equipe_class_section_id: Optional[str] = None,
        class_name: Optional[str] = None,
        taken_at: Optional[datetime] = None,
        price: int = 10000,
    ) -> list[Photo]:
        photos = []
        for key in storage_keys:
            photo = Photo(
                event_id=event_id,
                class_id=class_id,
                class_section_id=class_section_id,
                event_class_id=event_class_id,
                equipe_class_section_id=equipe_class_section_id,
                class_name=class_name,
                taken_at=taken_at,
                photographer_id=photographer_id,
                storage_key_original=key,
                price=price,
                status=PhotoStatus.PROCESSING,
                visibility=PhotoVisibility.DRAFT,
            )
            self.db.add(photo)
            photos.append(photo)
        await self.db.flush()
        return photos

    async def list_photos(
        self,
        photographer_id: uuid.UUID,
        event_id: Optional[uuid.UUID] = None,
        class_id: Optional[str] = None,
        visibility: Optional[PhotoVisibility] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Photo], int]:
        query = (
            select(Photo)
            .where(Photo.photographer_id == photographer_id)
            .options(selectinload(Photo.tags))
        )
        if event_id:
            query = query.where(Photo.event_id == event_id)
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
        if visibility:
            query = query.where(Photo.visibility == visibility)

        count_query = select(func.count()).select_from(query.subquery())
        total = (await self.db.execute(count_query)).scalar_one()

        query = query.order_by(Photo.created_at.desc())
        query = query.offset((page - 1) * page_size).limit(page_size)
        result = await self.db.execute(query)
        items = list(result.scalars().all())
        return items, total

    async def update_photos(
        self,
        photo_ids: list[uuid.UUID],
        photographer_id: uuid.UUID,
        tags: dict[PhotoTagType, str],
        prices: dict,
    ) -> list[Photo]:
        """The same tags and prices for several photos; all of them must be this photographer's, or none change.

        Only the tag types in `tags` are replaced ("" removes them), so class and
        start_number tags from auto-matching stay.
        """
        photos = await self._get_own_photos(photo_ids, photographer_id)
        if tags:
            await self.db.execute(
                delete(PhotoTag).where(
                    PhotoTag.photo_id.in_([photo.id for photo in photos]),
                    PhotoTag.type.in_(list(tags)),
                )
            )
            self.db.add_all(
                PhotoTag(photo_id=photo.id, type=tag_type, value=value)
                for photo in photos
                for tag_type, value in tags.items()
                if value
            )
        for photo in photos:
            self._set_prices(photo, prices)
        await self.db.flush()
        return photos

    async def _get_own_photos(
        self, photo_ids: list[uuid.UUID], photographer_id: uuid.UUID
    ) -> list[Photo]:
        unique_ids = set(photo_ids)
        result = await self.db.execute(select(Photo).where(Photo.id.in_(unique_ids)))
        photos = list(result.scalars().all())
        if len(photos) != len(unique_ids):
            raise NotFoundError("Photo not found")
        if any(photo.photographer_id != photographer_id for photo in photos):
            raise ForbiddenError("Not your photo")
        return photos

    @staticmethod
    def _set_prices(photo: Photo, prices: dict) -> None:
        for tier_id, amount in prices.items():
            setattr(photo, f"price_{tier_id}", amount)

    async def list_folders(
        self, photographer_id: uuid.UUID, event_id: Optional[uuid.UUID] = None
    ) -> list[PhotoFolder]:
        query = select(PhotoFolder).where(PhotoFolder.photographer_id == photographer_id)
        if event_id:
            query = query.where(PhotoFolder.event_id == event_id)
        result = await self.db.execute(query)
        # By name, the same way whatever the database collation
        return sorted(result.scalars().all(), key=lambda folder: folder.name.lower())

    async def create_folder(
        self, photographer_id: uuid.UUID, event_id: uuid.UUID, name: str
    ) -> PhotoFolder:
        if not await self.db.get(Event, event_id):
            raise NotFoundError("Event not found")
        await self._ensure_folder_name_free(photographer_id, event_id, name)

        folder = PhotoFolder(photographer_id=photographer_id, event_id=event_id, name=name)
        self.db.add(folder)
        await self.db.flush()
        await self.db.refresh(folder)
        return folder

    async def rename_folder(
        self, folder_id: uuid.UUID, photographer_id: uuid.UUID, name: str
    ) -> PhotoFolder:
        folder = await self._get_own_folder(folder_id, photographer_id)
        await self._ensure_folder_name_free(photographer_id, folder.event_id, name, folder.id)

        folder.name = name
        await self.db.flush()
        await self.db.refresh(folder)
        return folder

    async def delete_folder(self, folder_id: uuid.UUID, photographer_id: uuid.UUID) -> None:
        folder = await self._get_own_folder(folder_id, photographer_id)
        # Its photos stay, back in Uncategorised
        await self.db.execute(
            update(Photo).where(Photo.folder_id == folder.id).values(folder_id=None)
        )
        await self.db.delete(folder)
        await self.db.flush()

    async def move_photos_to_folder(
        self,
        photo_ids: list[uuid.UUID],
        photographer_id: uuid.UUID,
        folder_id: Optional[uuid.UUID],
    ) -> list[Photo]:
        """Photos into one of the photographer's folders (None = Uncategorised); all of them move, or none."""
        folder = await self._get_own_folder(folder_id, photographer_id) if folder_id else None
        photos = await self._get_own_photos(photo_ids, photographer_id)
        if folder and any(photo.event_id != folder.event_id for photo in photos):
            raise BadRequestError("Photos can only move to a folder of their own event")

        for photo in photos:
            photo.folder_id = folder.id if folder else None
        await self.db.flush()
        return photos

    async def _get_own_folder(self, folder_id: uuid.UUID, photographer_id: uuid.UUID) -> PhotoFolder:
        folder = await self.db.get(PhotoFolder, folder_id)
        # Another photographer's folder looks the same as a missing one
        if not folder or folder.photographer_id != photographer_id:
            raise NotFoundError("Folder not found")
        return folder

    async def _ensure_folder_name_free(
        self,
        photographer_id: uuid.UUID,
        event_id: uuid.UUID,
        name: str,
        folder_id: Optional[uuid.UUID] = None,
    ) -> None:
        # Compared here, not with SQL lower(), which skips Å/Ä/Ö under some database locales
        others = await self.list_folders(photographer_id, event_id)
        if any(f.id != folder_id and f.name.lower() == name.lower() for f in others):
            raise ConflictError("A folder with this name already exists")

    async def get_own_photo(self, photo_id: uuid.UUID, photographer_id: uuid.UUID) -> Photo:
        """The photo, if it is this photographer's (404 when it doesn't exist, 403 when it isn't theirs)."""
        (photo,) = await self._get_own_photos([photo_id], photographer_id)
        return photo

    async def delete_photo(self, photo_id: uuid.UUID, photographer_id: uuid.UUID) -> None:
        photo = await self.get_own_photo(photo_id, photographer_id)
        # A sold photo must stay: buyers download its original, and the sale holds the photographer's share
        sold = await self.db.scalar(
            select(func.count()).select_from(PhotoPurchase).where(PhotoPurchase.photo_id == photo.id)
        )
        if sold:
            raise ConflictError("This photo has been sold and can't be deleted")

        # Delete from storage
        for key in [photo.storage_key_original, photo.storage_key_preview, photo.storage_key_thumbnail, *download_cache_keys(photo.id)]:
            if key:
                await self.storage.delete_object(key)

        await self.db.delete(photo)
        await self.db.flush()

    async def get_photo_by_id(self, photo_id: uuid.UUID) -> Optional[Photo]:
        result = await self.db.execute(select(Photo).where(Photo.id == photo_id))
        return result.scalar_one_or_none()
