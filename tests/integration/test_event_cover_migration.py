import importlib.util
import os
import uuid
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url


def _load_migration():
    path = Path(__file__).parents[2] / "alembic/versions/20261205_0001_add_event_cover_photo.py"
    spec = importlib.util.spec_from_file_location("event_cover_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_event_cover_migration_clears_cover_when_photo_is_deleted():
    url = os.environ.get("MIGRATION_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set MIGRATION_TEST_DATABASE_URL to a disposable local test database")
    parsed = make_url(url)
    assert parsed.host in {"localhost", "127.0.0.1"} and parsed.database.endswith("_test")
    engine = create_engine(url)
    schema = f"migration_{uuid.uuid4().hex}"
    migration = _load_migration()
    event_id, photo_id = uuid.uuid4(), uuid.uuid4()
    try:
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            conn.execute(text("CREATE TABLE events (id uuid PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE photos (id uuid PRIMARY KEY, event_id uuid NOT NULL REFERENCES events)"))
            migration.op = Operations(MigrationContext.configure(conn))

            migration.upgrade()
            conn.execute(text("INSERT INTO events (id) VALUES (:e)"), {"e": event_id})
            conn.execute(text("INSERT INTO photos (id, event_id) VALUES (:p, :e)"), {"p": photo_id, "e": event_id})
            conn.execute(text("UPDATE events SET cover_photo_id = :p"), {"p": photo_id})
            # The photographer deletes the cover photo: allowed, and the event loses its cover
            conn.execute(text("DELETE FROM photos WHERE id = :p"), {"p": photo_id})
            assert conn.execute(text("SELECT cover_photo_id FROM events")).scalar_one() is None
            assert "ix_events_cover_photo_id" in {i["name"] for i in inspect(conn).get_indexes("events", schema=schema)}

            migration.downgrade()
            assert "cover_photo_id" not in {c["name"] for c in inspect(conn).get_columns("events", schema=schema)}
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    finally:
        engine.dispose()
