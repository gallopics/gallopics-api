from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Optional

from sqlalchemy import JSON, Boolean, ForeignKey, String, UniqueConstraint, and_
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.enums import (
    OrderStatus,
    PhotographerStatus,
    PhotoStatus,
    PhotoTagType,
    PhotoVisibility,
)
from app.services.pricing import QUALITY_TIERS, photo_price

if TYPE_CHECKING:
    from app.models.order import Order
    from app.models.user import User


def photo_preview_url(photo_id: uuid.UUID) -> str:
    return f"/api/v1/photographer/photos/{photo_id}/preview"


class Photographer(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "photographers"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), unique=True)
    slug: Mapped[str] = mapped_column(String, unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String)
    city: Mapped[Optional[str]] = mapped_column(String)
    country: Mapped[Optional[str]] = mapped_column(String)
    avatar_url: Mapped[Optional[str]] = mapped_column(String)
    phone: Mapped[Optional[str]] = mapped_column(String)
    is_available_to_hire: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[PhotographerStatus] = mapped_column(default=PhotographerStatus.PENDING)
    default_price_web: Mapped[Optional[int]] = mapped_column()
    default_price_high: Mapped[Optional[int]] = mapped_column()
    default_price_commercial: Mapped[Optional[int]] = mapped_column()
    highlights: Mapped[list[str]] = mapped_column(
        ARRAY(String).with_variant(JSON, "sqlite"),
        default=list,
    )
    # Stripe Connect account that receives this photographer's earnings.
    # The flags mirror Stripe and are refreshed from it (status check or account.updated webhook).
    stripe_account_id: Mapped[Optional[str]] = mapped_column(String, unique=True, index=True)
    stripe_details_submitted: Mapped[bool] = mapped_column(Boolean, default=False)
    stripe_transfers_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    stripe_payouts_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    stripe_requirements_due: Mapped[bool] = mapped_column(Boolean, default=False)

    user: Mapped["User"] = relationship("User", back_populates="photographer")
    photos: Mapped[list["Photo"]] = relationship(back_populates="photographer", cascade="all, delete-orphan")
    event_bookings: Mapped[list["PhotographerEventBooking"]] = relationship(
        back_populates="photographer",
        cascade="all, delete-orphan",
    )


class PhotographerEventBooking(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "photographer_event_bookings"
    __table_args__ = (
        UniqueConstraint("photographer_id", "event_id", name="uq_photographer_event_booking"),
    )

    photographer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("photographers.id"), index=True)
    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("events.id"), index=True)

    photographer: Mapped["Photographer"] = relationship(back_populates="event_bookings")


class PhotoFolder(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A photographer's own folder for sorting their photos in one event; never shown publicly."""

    __tablename__ = "photo_folders"

    photographer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("photographers.id"), index=True)
    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("events.id"), index=True)
    name: Mapped[str] = mapped_column(String)


class Photo(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "photos"

    event_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("events.id"), index=True)
    class_id: Mapped[Optional[uuid.UUID]] = mapped_column(index=True)
    class_section_id: Mapped[Optional[uuid.UUID]] = mapped_column(index=True)
    event_class_id: Mapped[Optional[str]] = mapped_column(String, index=True)
    equipe_class_section_id: Mapped[Optional[str]] = mapped_column(String, index=True)
    class_name: Mapped[Optional[str]] = mapped_column(String)
    photographer_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("photographers.id"), index=True)
    storage_key_original: Mapped[Optional[str]] = mapped_column(String)
    storage_key_preview: Mapped[Optional[str]] = mapped_column(String)
    storage_key_thumbnail: Mapped[Optional[str]] = mapped_column(String)
    taken_at: Mapped[Optional[datetime]] = mapped_column()
    equipe_start_id: Mapped[Optional[str]] = mapped_column(String, index=True)
    equipe_rider_id: Mapped[Optional[str]] = mapped_column(String, index=True)
    equipe_horse_id: Mapped[Optional[str]] = mapped_column(String, index=True)
    matched_at: Mapped[Optional[datetime]] = mapped_column()
    match_confidence: Mapped[Optional[str]] = mapped_column(String)
    match_delta_seconds: Mapped[Optional[int]] = mapped_column()
    match_source: Mapped[Optional[str]] = mapped_column(String)
    # Unused: superseded by the per-tier prices below
    price: Mapped[int] = mapped_column()
    # Own prices in öre; NULL follows the photographer's default (see pricing.py).
    price_web: Mapped[Optional[int]] = mapped_column()
    price_high: Mapped[Optional[int]] = mapped_column()
    price_commercial: Mapped[Optional[int]] = mapped_column()
    currency: Mapped[str] = mapped_column(String, default="SEK")
    status: Mapped[PhotoStatus] = mapped_column(default=PhotoStatus.PROCESSING)
    visibility: Mapped[PhotoVisibility] = mapped_column(default=PhotoVisibility.DRAFT)
    # The photographer's own folder; empty means Uncategorised
    folder_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        ForeignKey("photo_folders.id", ondelete="SET NULL"), index=True
    )

    photographer: Mapped["Photographer"] = relationship(back_populates="photos", lazy="selectin")
    tags: Mapped[list["PhotoTag"]] = relationship(back_populates="photo", cascade="all, delete-orphan")
    purchases: Mapped[list["PhotoPurchase"]] = relationship(back_populates="photo", cascade="all, delete-orphan")

    @property
    def photographer_display_name(self) -> Optional[str]:
        return self.photographer.display_name if self.photographer else None

    @property
    def photographer_avatar_url(self) -> Optional[str]:
        return self.photographer.avatar_url if self.photographer else None

    @property
    def prices(self) -> dict[str, int]:
        return {tier.id: photo_price(self, tier) for tier in QUALITY_TIERS.values()}

    @property
    def own_prices(self) -> dict[str, int | None]:
        return {tier_id: getattr(self, f"price_{tier_id}") for tier_id in QUALITY_TIERS}

    # None while a photo has no processed image, so clients can show their empty state
    @property
    def preview_url(self) -> Optional[str]:
        return photo_preview_url(self.id) if self.storage_key_preview else None

    @property
    def thumbnail_url(self) -> Optional[str]:
        return f"/api/v1/photographer/photos/{self.id}/thumbnail" if self.storage_key_thumbnail else None

    @property
    def file_name(self) -> Optional[str]:
        return self.storage_key_original.rsplit("/", 1)[-1] if self.storage_key_original else None


# Buyers only see and buy processed photos that have a watermarked preview
PUBLIC_PHOTO = and_(Photo.status == PhotoStatus.READY, Photo.storage_key_preview.is_not(None))


class PhotoTag(Base):
    __tablename__ = "photo_tags"

    photo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("photos.id"), primary_key=True)
    type: Mapped[PhotoTagType] = mapped_column(primary_key=True)
    value: Mapped[str] = mapped_column(String, primary_key=True)

    photo: Mapped["Photo"] = relationship(back_populates="tags")


class PhotoOrder(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "photo_orders"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    photo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("photos.id"), index=True)
    amount: Mapped[int] = mapped_column()
    currency: Mapped[str] = mapped_column(String, default="SEK")
    klarna_order_id: Mapped[Optional[str]] = mapped_column(String)
    status: Mapped[OrderStatus] = mapped_column(default=OrderStatus.PENDING)


class PhotoPurchase(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "photo_purchases"
    __table_args__ = (
        UniqueConstraint("order_id", "photo_id", "quality", name="uq_photo_purchase_order_photo_quality"),
    )

    order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("orders.id"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    photo_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("photos.id"), index=True)
    quality: Mapped[str] = mapped_column(String, default="original")
    amount: Mapped[int] = mapped_column()
    currency: Mapped[str] = mapped_column(String, default="SEK")
    # The photographer's share of `amount` and Gallopics' commission (öre), set at the sale
    photographer_id: Mapped[Optional[uuid.UUID]] = mapped_column(ForeignKey("photographers.id"), index=True)
    photographer_amount: Mapped[Optional[int]] = mapped_column()
    platform_fee: Mapped[Optional[int]] = mapped_column()
    # PayoutStatus: owed → transferred (→ reversed on refund) | cancelled | failed (retried)
    payout_status: Mapped[Optional[str]] = mapped_column(String, index=True)
    stripe_transfer_id: Mapped[Optional[str]] = mapped_column(String, index=True)

    order: Mapped["Order"] = relationship("Order")
    photo: Mapped["Photo"] = relationship(back_populates="purchases")
