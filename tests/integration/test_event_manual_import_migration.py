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
    path = Path(__file__).parents[2] / "alembic/versions/20261206_0001_add_event_manual_import.py"
    spec = importlib.util.spec_from_file_location("event_manual_import_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_manual_import_migration_marks_events_the_sync_never_stamped():
    url = os.environ.get("MIGRATION_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set MIGRATION_TEST_DATABASE_URL to a disposable local test database")
    parsed = make_url(url)
    assert parsed.host in {"localhost", "127.0.0.1"} and parsed.database.endswith("_test")
    engine = create_engine(url)
    schema = f"migration_{uuid.uuid4().hex}"
    migration = _load_migration()
    manual, synced, local = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    try:
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            conn.execute(
                text("CREATE TABLE events (id uuid PRIMARY KEY, equipe_id text, equipe_last_seen_at timestamptz)")
            )
            conn.execute(
                text("INSERT INTO events VALUES (:m, '79213', NULL), (:s, '84500', now()), (:l, NULL, NULL)"),
                {"m": manual, "s": synced, "l": local},
            )
            migration.op = Operations(MigrationContext.configure(conn))

            migration.upgrade()
            flags = dict(conn.execute(text("SELECT id, is_manual_import FROM events")).all())
            assert flags == {manual: True, synced: False, local: False}
            # New rows get the default without naming the column
            conn.execute(text("INSERT INTO events (id) VALUES (:e)"), {"e": uuid.uuid4()})
            assert conn.execute(text("SELECT count(*) FROM events WHERE is_manual_import IS NULL")).scalar_one() == 0

            migration.upgrade()  # running it twice changes nothing
            migration.downgrade()
            assert "is_manual_import" not in {c["name"] for c in inspect(conn).get_columns("events", schema=schema)}
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
    finally:
        engine.dispose()
