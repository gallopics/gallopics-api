"""add an admin-chosen cover photo to events

Revision ID: 20261205_0001
Revises: 20261114_0001
Create Date: 2026-12-05
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa

from alembic import op

revision: str = "20261205_0001"
down_revision: Union[str, None] = "20261114_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(table_name: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table_name):
        return set()
    return {column["name"] for column in inspector.get_columns(table_name)}


def upgrade() -> None:
    # Existing events get no cover, so the site keeps showing their newest photo
    if "cover_photo_id" not in _columns("events"):
        op.add_column("events", sa.Column("cover_photo_id", sa.Uuid(), nullable=True))
        op.create_index("ix_events_cover_photo_id", "events", ["cover_photo_id"])
        op.create_foreign_key(
            "fk_events_cover_photo_id_photos",
            "events",
            "photos",
            ["cover_photo_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    if "cover_photo_id" in _columns("events"):
        op.drop_constraint("fk_events_cover_photo_id_photos", "events", type_="foreignkey")
        op.drop_index("ix_events_cover_photo_id", table_name="events")
        op.drop_column("events", "cover_photo_id")
