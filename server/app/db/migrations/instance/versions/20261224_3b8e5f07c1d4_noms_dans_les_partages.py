"""option de partage : montrer le nom des personnes (masqués d'office, partages existants compris)

Revision ID: 3b8e5f07c1d4
Revises: 9e4b7c21a5d0
Create Date: 2026-12-24 03:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3b8e5f07c1d4"
down_revision: str | Sequence[str] | None = "9e4b7c21a5d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("share") as batch:
        batch.add_column(sa.Column("show_people", sa.Boolean(), server_default=sa.text("0"), nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("share") as batch:
        batch.drop_column("show_people")
