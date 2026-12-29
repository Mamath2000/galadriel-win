"""double authentification sans codes de secours (homelab#419)

Revision ID: 2b9d6e1f7a30
Revises: 8e2b5a7c4d19
Create Date: 2026-12-29 11:30:00.000000

Téléphone perdu : le propriétaire, ou la console, réinitialise la double authentification du compte.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "2b9d6e1f7a30"
down_revision: str | Sequence[str] | None = "8e2b5a7c4d19"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("recovery_code")


def downgrade() -> None:
    op.create_table(
        "recovery_code",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"], name=op.f("fk_recovery_code_user_id_user"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "digest", name=op.f("pk_recovery_code")),
    )
