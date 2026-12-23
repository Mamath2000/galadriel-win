"""réglages du serveur modifiés dans la console

Revision ID: 4d7a9c1e6b52
Revises: b81e4d2f6a07
Create Date: 2026-12-25 09:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "4d7a9c1e6b52"
down_revision: str | Sequence[str] | None = "b81e4d2f6a07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "server_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("public_url", sa.String(length=300), server_default="", nullable=False),
        sa.Column("max_scans", sa.Integer(), server_default="1", nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_server_settings")),
    )


def downgrade() -> None:
    op.drop_table("server_settings")
