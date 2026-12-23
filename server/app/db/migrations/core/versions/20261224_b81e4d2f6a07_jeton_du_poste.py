"""jeton du poste GalWin et délai du transfert vers l'atelier (homelab#507)

Revision ID: b81e4d2f6a07
Revises: a3f5c0d7e912
Create Date: 2026-12-24 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b81e4d2f6a07"
down_revision: str | Sequence[str] | None = "a3f5c0d7e912"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("sync_station") as batch:
        batch.add_column(sa.Column("token_hash", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("token_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("transfer_delay", sa.Integer(), server_default="3600", nullable=False))
        batch.create_unique_constraint(batch.f("uq_sync_station_token_hash"), ["token_hash"])


def downgrade() -> None:
    with op.batch_alter_table("sync_station") as batch:
        batch.drop_constraint(batch.f("uq_sync_station_token_hash"), type_="unique")
        batch.drop_column("transfer_delay")
        batch.drop_column("token_at")
        batch.drop_column("token_hash")
