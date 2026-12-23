"""poste GalWin du propriétaire, un par instance (homelab#507)

Revision ID: a3f5c0d7e912
Revises: c47a1e9b30d5
Create Date: 2026-12-23 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a3f5c0d7e912"
down_revision: str | Sequence[str] | None = "c47a1e9b30d5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sync_station",
        sa.Column("instance_id", sa.String(length=32), nullable=False),
        sa.Column("device_id", sa.String(length=63), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("added_at", sa.DateTime(), nullable=False),
        sa.Column("connected", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("last_seen", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"], name=op.f("fk_sync_station_user_id_user"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("instance_id", name=op.f("pk_sync_station")),
        sa.UniqueConstraint("device_id", name=op.f("uq_sync_station_device_id")),
    )
    op.create_index(op.f("ix_sync_station_user_id"), "sync_station", ["user_id"])


def downgrade() -> None:
    op.drop_table("sync_station")
