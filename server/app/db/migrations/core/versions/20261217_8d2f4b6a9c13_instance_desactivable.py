"""instance désactivable

Revision ID: 8d2f4b6a9c13
Revises: 15a03ddd2d66
Create Date: 2026-12-17 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "8d2f4b6a9c13"
down_revision: str | Sequence[str] | None = "15a03ddd2d66"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ALTER TABLE simple : recréer la table `instance` supprimerait ses comptes en cascade
    op.add_column("instance", sa.Column("disabled_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("instance", "disabled_at")
