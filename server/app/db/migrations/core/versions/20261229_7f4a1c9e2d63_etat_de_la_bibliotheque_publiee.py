"""ce qui empêche le serveur de recevoir la bibliothèque du PC (homelab#537)

Revision ID: 7f4a1c9e2d63
Revises: 2b9d6e1f7a30
Create Date: 2026-12-29 23:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7f4a1c9e2d63"
down_revision: str | Sequence[str] | None = "2b9d6e1f7a30"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("sync_station") as batch:
        batch.add_column(sa.Column("library_problem", sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("sync_station") as batch:
        batch.drop_column("library_problem")
