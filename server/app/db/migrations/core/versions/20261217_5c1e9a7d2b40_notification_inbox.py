"""notification quotidienne de la boîte d'arrivée (homelab#472)

Revision ID: 5c1e9a7d2b40
Revises: 7b3e02c4d9a1
Create Date: 2026-12-17 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5c1e9a7d2b40"
down_revision: str | Sequence[str] | None = "7b3e02c4d9a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ALTER TABLE simple, pas de recréation : la table garde son compteur (un numéro de compte n'est jamais réattribué)
    op.add_column("user", sa.Column("notify_inbox", sa.Boolean(), server_default=sa.text("1"), nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("user") as batch:
        batch.drop_column("notify_inbox")
