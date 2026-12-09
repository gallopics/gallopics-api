"""mark events an admin imported by hand, so the nightly sync keeps them active

Revision ID: 20261206_0001
Revises: 20261205_0001
Create Date: 2026-12-06
"""

from collections.abc import Sequence
from typing import Union

import sqlalchemy as sa

from alembic import op

revision: str = "20261206_0001"
down_revision: Union[str, None] = "20261205_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(table_name: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table_name):
        return set()
    return {column["name"] for column in inspector.get_columns(table_name)}


def upgrade() -> None:
    if "is_manual_import" not in _columns("events"):
        op.add_column(
            "events",
            sa.Column("is_manual_import", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
        # Equipe events the sync never stamped are the earlier manual imports (and a few older
        # events); the sync has always skipped them, and now keeps skipping them once it sees them
        op.execute(
            "UPDATE events SET is_manual_import = true "
            "WHERE equipe_id IS NOT NULL AND equipe_last_seen_at IS NULL"
        )


def downgrade() -> None:
    if "is_manual_import" in _columns("events"):
        op.drop_column("events", "is_manual_import")
