"""identité stable des dossiers, lue dans leur `.galadriel.json` (homelab#509)

Revision ID: 9e4b7c21a5d0
Revises: c84d1f60ae27
Create Date: 2026-12-23 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9e4b7c21a5d0"
down_revision: str | Sequence[str] | None = "c84d1f60ae27"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("folder") as batch:
        batch.add_column(sa.Column("uid", sa.String(length=32), nullable=True))
        batch.create_index(batch.f("ix_folder_uid"), ["uid"], unique=True)


def downgrade() -> None:
    with op.batch_alter_table("folder") as batch:
        batch.drop_index(batch.f("ix_folder_uid"))
        batch.drop_column("uid")
