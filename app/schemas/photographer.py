import uuid
from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from app.models.enums import OrderStatus, PhotoStatus, PhotoTagType, PhotoVisibility
from app.services.pricing import validate_price


class PhotoTagResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    type: PhotoTagType
    value: str


class PhotoPrices(BaseModel):
    """Price per quality tier, in öre."""

    web: int
    high: int
    commercial: int


class PhotoResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    event_id: uuid.UUID
    class_id: Optional[uuid.UUID] = None
    class_section_id: Optional[uuid.UUID] = None
    event_class_id: Optional[str] = None
    equipe_class_section_id: Optional[str] = None
    class_name: Optional[str] = None
    photographer_id: uuid.UUID
    photographer_display_name: Optional[str] = None
    photographer_avatar_url: Optional[str] = None
    prices: PhotoPrices
    currency: str
    status: PhotoStatus
    visibility: PhotoVisibility
    tags: list[PhotoTagResponse] = []
    # Watermarked preview and 300px thumbnail; storage keys and originals are never exposed
    preview_url: Optional[str] = None
    thumbnail_url: Optional[str] = None
    taken_at: Optional[datetime] = None
    equipe_start_id: Optional[str] = None
    equipe_rider_id: Optional[str] = None
    equipe_horse_id: Optional[str] = None
    matched_at: Optional[datetime] = None
    match_confidence: Optional[str] = None
    match_delta_seconds: Optional[int] = None
    match_source: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("taken_at", "matched_at", when_used="json")
    def serialize_optional_utc_datetime(self, value: Optional[datetime]) -> Optional[str]:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        else:
            value = value.astimezone(timezone.utc)
        return value.isoformat().replace("+00:00", "Z")


class OwnPhotoResponse(PhotoResponse):
    """A photo as its own photographer sees it in the workspace."""

    file_name: Optional[str] = None
    # Private to the photographer, so not on PhotoResponse
    folder_id: Optional[uuid.UUID] = None
    own_prices: dict[str, int | None]


class PublicPhotographerResponse(BaseModel):
    """A photographer's public profile, readable by anyone: no contact details or account ids."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    display_name: str
    city: Optional[str] = None
    country: Optional[str] = None
    avatar_url: Optional[str] = None
    is_available_to_hire: bool
    highlights: list[str] = []
    status: str
    created_at: datetime
    updated_at: datetime


class PhotographerResponse(PublicPhotographerResponse):
    """The photographer's own profile (also phone and user id)."""

    user_id: uuid.UUID
    phone: Optional[str] = None


class UpsertPhotographerProfileRequest(BaseModel):
    slug: Optional[str] = None
    display_name: str
    city: Optional[str] = None
    country: Optional[str] = None
    avatar_url: Optional[str] = None
    phone: Optional[str] = None
    is_available_to_hire: Optional[bool] = None


class FileInfo(BaseModel):
    filename: str
    content_type: str


class CreateUploadSessionRequest(BaseModel):
    event_id: uuid.UUID
    class_id: Optional[uuid.UUID] = None
    class_section_id: Optional[uuid.UUID] = None
    event_class_id: Optional[str] = None
    equipe_class_section_id: Optional[str] = None
    class_name: Optional[str] = None
    taken_at: Optional[datetime] = None
    files: list[FileInfo]


class PresignedUploadURL(BaseModel):
    filename: str
    upload_url: str
    storage_key: str


class UploadSessionResponse(BaseModel):
    session_id: str
    uploads: list[PresignedUploadURL]


class CompleteUploadRequest(BaseModel):
    session_id: str


class UpdatePhotoPricesFields(BaseModel):
    """Prices in öre; omitted tiers stay unchanged, null follows the default."""

    web: Optional[int] = None
    high: Optional[int] = None
    commercial: Optional[int] = None

    @field_validator("web", "high", "commercial")
    @classmethod
    def validate_amount(cls, value: Optional[int]) -> Optional[int]:
        return None if value is None else validate_price(value)


class PhotographerPricesResponse(BaseModel):
    defaults: dict[str, int | None]
    effective: PhotoPrices


class UpdatePhotosRequest(BaseModel):
    """The same details for several photos at once.

    rider/horse: left out = keep, "" or null = remove, text = set. Other tag
    types (class, start_number) are never touched.
    """

    photo_ids: list[uuid.UUID] = Field(min_length=1, max_length=1000)
    rider: Optional[str] = None
    horse: Optional[str] = None
    prices: Optional[UpdatePhotoPricesFields] = None

    @field_validator("photo_ids")
    @classmethod
    def validate_unique(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("Photo IDs must be unique")
        return value

    @field_validator("rider", "horse")
    @classmethod
    def strip_tag(cls, value: Optional[str]) -> str:
        return (value or "").strip()

    @model_validator(mode="after")
    def require_change(self) -> "UpdatePhotosRequest":
        if not self.tag_changes() and not (self.prices and self.prices.model_fields_set):
            raise ValueError("Nothing to update")
        return self

    def tag_changes(self) -> dict[PhotoTagType, str]:
        """Only the tag types the request sent; "" means remove."""
        fields = {"rider": PhotoTagType.RIDER, "horse": PhotoTagType.HORSE}
        return {
            tag_type: getattr(self, name)
            for name, tag_type in fields.items()
            if name in self.model_fields_set
        }


FOLDER_NAME_MAX_LENGTH = 60
# Shown for photos without a folder, so no real folder may take the name
UNCATEGORISED_FOLDER_NAME = "Uncategorised"


def _validate_folder_name(value: str) -> str:
    name = value.strip()
    if not name:
        raise ValueError("Folder name is required")
    if len(name) > FOLDER_NAME_MAX_LENGTH:
        raise ValueError(f"Folder name can be at most {FOLDER_NAME_MAX_LENGTH} characters")
    if name.lower() == UNCATEGORISED_FOLDER_NAME.lower():
        raise ValueError(f'"{UNCATEGORISED_FOLDER_NAME}" is reserved')
    return name


class PhotoFolderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    event_id: uuid.UUID
    name: str
    created_at: datetime
    updated_at: datetime


class CreatePhotoFolderRequest(BaseModel):
    event_id: uuid.UUID
    name: str

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _validate_folder_name(value)


class RenamePhotoFolderRequest(BaseModel):
    name: str

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _validate_folder_name(value)


class MovePhotosToFolderRequest(BaseModel):
    """Several photos into one folder; folder_id null moves them back to Uncategorised."""

    photo_ids: list[uuid.UUID] = Field(min_length=1, max_length=1000)
    # Required, so a request that leaves it out can't empty folders by accident
    folder_id: Optional[uuid.UUID]


class HighlightsResponse(BaseModel):
    highlights: list[str]


class UpdateHighlightsRequest(BaseModel):
    photo_ids: list[str]


class PhotoOrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    photo_id: uuid.UUID
    amount: int
    currency: str
    status: OrderStatus
    klarna_order_id: Optional[str] = None
    created_at: datetime
    updated_at: datetime
