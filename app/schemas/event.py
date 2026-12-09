import uuid
from datetime import date, datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict

from app.models.enums import EventStatus, MatchStatus


class EventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tdb_id: Optional[str] = None
    equipe_id: Optional[str] = None
    name: str
    slug: str
    discipline: Optional[str] = None
    horse_type: Optional[str] = None
    organizer_name: Optional[str] = None
    district: Optional[str] = None
    venue_name: Optional[str] = None
    city: Optional[str] = None
    country: str
    start_date: date
    end_date: Optional[date] = None
    status: EventStatus
    is_sustainable: bool
    is_active_from_equipe: bool
    equipe_last_seen_at: Optional[datetime] = None
    match_status: MatchStatus
    match_score: Optional[float] = None
    photo_count: Optional[int] = None
    cover_photo_id: Optional[uuid.UUID] = None
    # Preview of the admin's cover photo while it is public; null means "use the newest photo".
    # Filled only by the event list, event detail and admin cover endpoints (EventService.attach_cover_images);
    # elsewhere it stays null.
    cover_image: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class ImportedEventResponse(EventResponse):
    # False when the show was already on Gallopics and the import updated it
    created: bool


class EventFilters(BaseModel):
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    discipline: Optional[str] = None
    horse_type: Optional[str] = None
    district: Optional[str] = None
    organizer: Optional[str] = None
    status: Optional[EventStatus] = None
    is_sustainable: Optional[bool] = None
    search: Optional[str] = None
    has_photos: Optional[bool] = None
    include_inactive: bool = False


class EventResultResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    event_id: uuid.UUID
    class_name: Optional[str] = None
    participant_name: str
    horse_name: Optional[str] = None
    ranking: Optional[int] = None
    score: Optional[str] = None
    published_at: Optional[datetime] = None


class EventClassSectionResponse(BaseModel):
    id: str
    meeting_class_id: Optional[str] = None
    categories: list[str] = []
    sec_per_start: Optional[int] = None
    finish_at: Optional[str] = None
    state: Optional[str] = None
    total: Optional[int] = None


class EventClassSectionStartResponse(BaseModel):
    id: str
    rider_id: Optional[str] = None
    horse_id: Optional[str] = None
    rider_name: Optional[str] = None
    horse_name: Optional[str] = None
    start_no: Optional[str] = None
    result_at: Optional[str] = None


class EventClassResponse(BaseModel):
    id: str
    name: str
    class_no: Optional[str] = None
    date: date
    start_time: Optional[str] = None
    arena: str
    discipline: Optional[str] = None
    position: int = 0
    class_sections: list[EventClassSectionResponse] = []


class EventScheduleDayResponse(BaseModel):
    date: date
    classes: list[EventClassResponse]


class EventScheduleResponse(BaseModel):
    event_id: uuid.UUID
    equipe_meeting_id: str
    classes_count: int
    days: list[EventScheduleDayResponse]
