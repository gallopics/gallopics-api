import asyncio
import uuid
from datetime import date, datetime

import httpx
import pytest
import respx
from sqlalchemy import func, select
from sqlalchemy import inspect as sa_inspect
from tenacity import wait_none

from app.exceptions import BadRequestError, ExternalServiceError, NotFoundError
from app.integrations.equipe.client import EquipeClient
from app.models.enums import PhotographerStatus, PhotoStatus, PhotoVisibility, UserRole
from app.models.event import Event
from app.models.photographer import Photo, Photographer
from app.models.user import User
from app.schemas.event import EventFilters
from app.services.event_service import EventService
from tests.factories import make_event


@pytest.fixture
def service(db_session):
    return EventService(db_session)


async def test_create_event(service, db_session):
    data = make_event(name="Grand Prix")
    event = await service.create_event(data)
    assert event.name == "Grand Prix"
    assert event.id is not None


async def test_create_event_generates_slug(service):
    data = make_event(name="Stockholm Open", slug=None)
    event = await service.create_event(data)
    assert "stockholm-open" in event.slug


async def test_get_event_by_id(service):
    data = make_event()
    created = await service.create_event(data)
    found = await service.get_event(created.id)
    assert found.id == created.id


async def test_get_event_by_id_not_found(service):
    with pytest.raises(NotFoundError):
        await service.get_event(uuid.uuid4())


async def test_get_event_by_slug(service):
    data = make_event(slug="unique-slug-123")
    await service.create_event(data)
    found = await service.get_event_by_slug("unique-slug-123")
    assert found.slug == "unique-slug-123"


async def test_list_events_empty(service):
    items, total = await service.list_events(EventFilters())
    assert items == []
    assert total == 0


async def test_list_events_with_data(service):
    for i in range(3):
        await service.create_event(make_event(name=f"Event {i}"))
    items, total = await service.list_events(EventFilters())
    assert total == 3
    assert len(items) == 3


async def test_list_events_filter_by_discipline(service):
    await service.create_event(make_event(discipline="dressage"))
    await service.create_event(make_event(discipline="jumping"))
    items, total = await service.list_events(EventFilters(discipline="dressage"))
    assert total == 1
    assert items[0].discipline == "dressage"


async def test_list_events_filter_by_date_range(service):
    await service.create_event(make_event(start_date=date(2026, 1, 10)))
    await service.create_event(make_event(start_date=date(2026, 6, 15)))
    await service.create_event(make_event(start_date=date(2026, 12, 1)))
    items, total = await service.list_events(
        EventFilters(date_from=date(2026, 6, 1), date_to=date(2026, 6, 30))
    )
    assert total == 1


async def test_list_events_pagination(service):
    for i in range(25):
        await service.create_event(make_event(name=f"Event {i}", start_date=date(2026, 1, i + 1)))
    items, total = await service.list_events(EventFilters(), page=2, page_size=10)
    assert total == 25
    assert len(items) == 10


async def test_upsert_event_by_tdb_id_creates_new(service):
    data = make_event(name="New Event")
    event, is_new = await service.upsert_event_by_tdb_id("tdb-001", data)
    assert is_new is True
    assert event.tdb_id == "tdb-001"


async def test_upsert_event_by_tdb_id_updates_existing(service):
    data = make_event(name="Original")
    event1, _ = await service.upsert_event_by_tdb_id("tdb-002", data)

    data2 = make_event(name="Updated")
    event2, is_new = await service.upsert_event_by_tdb_id("tdb-002", data2)
    assert is_new is False
    assert event2.name == "Updated"
    assert event2.id == event1.id


async def test_upsert_event_by_equipe_id_creates_new(service):
    data = make_event(name="Equipe Event", country="SWE")
    event, is_new = await service.upsert_event_by_equipe_id("90019", data)
    assert is_new is True
    assert event.equipe_id == "90019"
    assert event.name == "Equipe Event"


async def test_upsert_event_by_equipe_id_updates_existing_tdb_event(service):
    event1, _ = await service.upsert_event_by_tdb_id("8223", make_event(name="TDB Event"))

    data = make_event(name="Equipe Event", tdb_id="8223", country="SWE")
    event2, is_new = await service.upsert_event_by_equipe_id("90019", data)

    assert is_new is False
    assert event2.id == event1.id
    assert event2.equipe_id == "90019"
    assert event2.name == "Equipe Event"


async def test_sync_from_tdb_returns_error_samples(service):
    class FakeTDBClient:
        async def search_events(self):
            return [{"id": "tdb-bad", "name": "Bad Event", "start_date": None}]

    result = await service.sync_from_tdb(FakeTDBClient())

    assert result["created"] == 0
    assert result["updated"] == 0
    assert result["errors"] == 1
    assert result["error_samples"][0]["tdb_id"] == "tdb-bad"
    assert result["error_samples"][0]["name"] == "Bad Event"
    assert result["error_samples"][0]["error"]


async def test_sync_from_equipe_populates_events_table(service):
    class FakeEquipeClient:
        async def get_meetings(self, params=None):
            assert params == {"country": "swe"}
            return [
                {
                    "id": 78298,
                    "display_name": "Swedish Dressage",
                    "start_on": "2026-05-13",
                    "equipe_id": 90019,
                    "venue_country": "SWE",
                    "discipline": "dressage",
                }
            ]

    result = await service.sync_from_equipe(FakeEquipeClient())

    assert result["created"] == 1
    assert result["updated"] == 0
    items, total = await service.list_events(EventFilters())
    assert total == 1
    assert items[0].equipe_id == "90019"
    assert items[0].country == "SWE"


async def test_sync_from_equipe_skips_non_swedish_meetings(service):
    class FakeEquipeClient:
        async def get_meetings(self, params=None):
            return [
                {
                    "id": 78298,
                    "display_name": "British Dressage",
                    "start_on": "2026-05-13",
                    "equipe_id": 90019,
                    "venue_country": "GBR",
                }
            ]

    result = await service.sync_from_equipe(FakeEquipeClient())

    assert result["created"] == 0
    assert result["skipped"] == 1


async def test_sync_from_equipe_deactivates_stale_events_without_photos(service, db_session):
    stale = await service.create_event(
        make_event(
            name="Old Equipe Event",
            equipe_id="old-1",
            country="SWE",
            equipe_last_seen_at=datetime.utcnow(),
        )
    )

    class FakeEquipeClient:
        async def get_meetings(self, params=None):
            return [
                {
                    "id": "current-1",
                    "display_name": "Current Equipe Event",
                    "start_on": "2026-06-10",
                    "venue_country": "SWE",
                }
            ]

    result = await service.sync_from_equipe(FakeEquipeClient())
    await db_session.refresh(stale)

    assert result["deactivated"] == 1
    assert stale.is_active_from_equipe is False

    items, total = await service.list_events(EventFilters())
    assert total == 1
    assert items[0].equipe_id == "current-1"

    all_items, all_total = await service.list_events(EventFilters(include_inactive=True))
    assert all_total == 2
    assert {event.equipe_id for event in all_items} == {"old-1", "current-1"}


async def test_sync_from_equipe_keeps_stale_events_with_uploaded_photos(service, db_session):
    stale = await service.create_event(
        make_event(name="Uploaded Equipe Event", equipe_id="old-with-photo", country="SWE")
    )
    user = User(
        clerk_user_id="clerk_stale_event_photo_user",
        email="stale-photo@test.com",
        role=UserRole.PHOTOGRAPHER,
    )
    db_session.add(user)
    await db_session.flush()
    photographer = Photographer(
        user_id=user.id,
        slug="stale-photo-photographer",
        display_name="Stale Photo Photographer",
        status=PhotographerStatus.APPROVED,
    )
    db_session.add(photographer)
    await db_session.flush()
    db_session.add(
        Photo(
            event_id=stale.id,
            photographer_id=photographer.id,
            storage_key_original="originals/stale-photo.jpg",
            price=10000,
            status=PhotoStatus.READY,
            visibility=PhotoVisibility.DRAFT,
        )
    )
    await db_session.flush()

    class FakeEquipeClient:
        async def get_meetings(self, params=None):
            return [
                {
                    "id": "current-2",
                    "display_name": "Current Equipe Event",
                    "start_on": "2026-06-10",
                    "venue_country": "SWE",
                }
            ]

    result = await service.sync_from_equipe(FakeEquipeClient())
    await db_session.refresh(stale)

    assert result["deactivated"] == 0
    assert stale.is_active_from_equipe is True

    items, total = await service.list_events(EventFilters())
    assert total == 2
    assert {event.equipe_id for event in items} == {"old-with-photo", "current-2"}


async def test_import_equipe_meeting_creates_manual_active_event(service):
    class FakeEquipeClient:
        async def get_meeting_schedule(self, meeting_id):
            assert meeting_id == "79213"
            return {
                "id": 79213,
                "display_name": "Ängelholms Ryttarförening",
                "start_on": "2026-05-16",
                "end_on": "2026-05-17",
                "equipe_id": 91417,
                "tdb_id": "82848",
                "venue_country": "SWE",
                "discipline": "show_jumping",
            }

    event, is_new = await service.import_equipe_meeting(FakeEquipeClient(), "79213")

    assert is_new is True
    assert event.equipe_id == "91417"
    assert event.name == "Ängelholms Ryttarförening"
    assert event.is_active_from_equipe is True
    assert event.is_manual_import is True


async def test_import_equipe_meeting_again_updates_without_duplicate(service, db_session):
    class FakeEquipeClient:
        name = "First Name"

        async def get_meeting_schedule(self, meeting_id):
            return {
                "id": 84011,
                "display_name": self.name,
                "start_on": "2026-03-07",
                "venue_country": "SWE",
            }

    client = FakeEquipeClient()
    first, first_is_new = await service.import_equipe_meeting(client, "84011")
    client.name = "Renamed Show"
    again, again_is_new = await service.import_equipe_meeting(client, "84011")

    assert first_is_new is True
    assert again_is_new is False
    assert again.id == first.id
    assert again.name == "Renamed Show"
    count = await db_session.scalar(select(func.count()).select_from(Event).where(Event.equipe_id == "84011"))
    assert count == 1
    # The admin route builds its response from these without awaiting: on Postgres an unloaded one was a 500
    for event in (first, again):
        assert not {"created_at", "updated_at"} & sa_inspect(event).unloaded


@pytest.mark.parametrize("meeting_id", ["abc", "84011x", "", "８４０"])
async def test_import_equipe_meeting_rejects_non_numeric_id(service, meeting_id):
    class FakeEquipeClient:
        async def get_meeting_schedule(self, meeting_id):
            raise AssertionError("Equipe must not be called")

    with pytest.raises(BadRequestError):
        await service.import_equipe_meeting(FakeEquipeClient(), meeting_id)


@pytest.fixture
async def equipe_client_without_retry_wait(monkeypatch):
    # The real client (3 tries), without the 1–10 s waits between them
    monkeypatch.setattr(EquipeClient.get_meeting_schedule.retry, "wait", wait_none())
    client = EquipeClient("https://equipe.test/api/v1")
    yield client
    await client.close()


@respx.mock
async def test_import_equipe_meeting_unknown_show_is_not_found(service, equipe_client_without_retry_wait):
    route = respx.get("https://equipe.test/api/v1/meetings/99999/schedule").mock(return_value=httpx.Response(404))

    with pytest.raises(NotFoundError, match="99999"):
        await service.import_equipe_meeting(equipe_client_without_retry_wait, "99999")
    # A 404 is an answer, not a hiccup: asked once
    assert route.call_count == 1


@respx.mock
async def test_import_equipe_meeting_equipe_down_is_external_error(service, equipe_client_without_retry_wait):
    route = respx.get("https://equipe.test/api/v1/meetings/84011/schedule").mock(return_value=httpx.Response(503))

    with pytest.raises(ExternalServiceError):
        await service.import_equipe_meeting(equipe_client_without_retry_wait, "84011")
    assert route.call_count == 3


async def test_import_equipe_meeting_gives_up_after_the_deadline(service, monkeypatch):
    import app.services.event_service as event_service

    monkeypatch.setattr(event_service, "EQUIPE_IMPORT_DEADLINE_SECONDS", 0.05)

    class SlowEquipeClient:
        async def get_meeting_schedule(self, meeting_id):
            await asyncio.sleep(5)

    with pytest.raises(ExternalServiceError, match="too long"):
        await service.import_equipe_meeting(SlowEquipeClient(), "84011")


async def test_sync_from_equipe_keeps_manual_imports_not_in_recent(service, db_session):
    manual = await service.create_event(
        make_event(
            name="Manual Equipe Event",
            equipe_id="manual-1",
            country="SWE",
            equipe_last_seen_at=None,
        )
    )

    class FakeEquipeClient:
        async def get_meetings(self, params=None):
            return [
                {
                    "id": "current-3",
                    "display_name": "Current Equipe Event",
                    "start_on": "2026-06-10",
                    "venue_country": "SWE",
                }
            ]

    result = await service.sync_from_equipe(FakeEquipeClient())
    await db_session.refresh(manual)

    assert result["deactivated"] == 0
    assert manual.is_active_from_equipe is True


async def test_sync_keeps_a_manual_import_after_it_leaves_the_recent_feed(service, db_session):
    show = {"id": 84011, "display_name": "Imported Show", "start_on": "2026-11-20", "venue_country": "SWE"}
    other = {"id": 84500, "display_name": "Other Show", "start_on": "2026-12-01", "venue_country": "SWE"}

    class FakeEquipeClient:
        def __init__(self, recent):
            self.recent = recent

        async def get_meeting_schedule(self, meeting_id):
            return show

        async def get_meetings(self, params=None):
            return self.recent

    event, _ = await service.import_equipe_meeting(FakeEquipeClient([]), "84011")
    # The sync sees it in the recent feed once (and stamps it), then the show leaves the feed
    await service.sync_from_equipe(FakeEquipeClient([show, other]))
    await db_session.refresh(event)
    assert event.equipe_last_seen_at is not None
    await service.sync_from_equipe(FakeEquipeClient([other]))
    await db_session.refresh(event)

    assert event.is_active_from_equipe is True
    assert event.is_manual_import is True


async def test_sync_still_deactivates_a_synced_show_that_left_the_feed(service, db_session):
    show = {"id": 84012, "display_name": "Synced Show", "start_on": "2026-11-20", "venue_country": "SWE"}
    other = {"id": 84500, "display_name": "Other Show", "start_on": "2026-12-01", "venue_country": "SWE"}

    class FakeEquipeClient:
        def __init__(self, recent):
            self.recent = recent

        async def get_meetings(self, params=None):
            return self.recent

    await service.sync_from_equipe(FakeEquipeClient([show, other]))
    result = await service.sync_from_equipe(FakeEquipeClient([other]))

    assert result["deactivated"] == 1


async def test_update_event(service):
    event = await service.create_event(make_event(name="Old Name"))
    updated = await service.update_event(event.id, {"name": "New Name"})
    assert updated.name == "New Name"


async def test_get_event_results_empty(service):
    event = await service.create_event(make_event())
    results = await service.get_event_results(event.id)
    assert results == []


async def test_upsert_event_results(service):
    event = await service.create_event(make_event())
    results = await service.upsert_event_results(event.id, [
        {"participant_name": "Alice", "horse_name": "Thunder", "ranking": 1},
        {"participant_name": "Bob", "horse_name": "Storm", "ranking": 2},
    ])
    assert len(results) == 2
    assert results[0].participant_name == "Alice"
