"""jeton du lien secret gardé en clair, pour être réaffiché (homelab#520) ; les liens déjà créés n'en ont pas

Revision ID: b693e01248d0
Revises: 3b8e5f07c1d4
Create Date: 2026-12-26 13:03:16.277913

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b693e01248d0"
down_revision: str | Sequence[str] | None = "3b8e5f07c1d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("share") as batch:
        batch.add_column(sa.Column("secret_token", sa.String(length=64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("share") as batch:
        batch.drop_column("secret_token")
