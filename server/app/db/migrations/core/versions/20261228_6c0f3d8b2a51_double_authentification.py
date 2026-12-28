"""double authentification et appareils de confiance (homelab#419)

Revision ID: 6c0f3d8b2a51
Revises: 4d7a9c1e6b52
Create Date: 2026-12-28 11:00:00.000000

Rien n'est perdu : les sessions ouvertes restent complètes (`full`) et aucun compte n'a encore de second facteur.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "6c0f3d8b2a51"
down_revision: str | Sequence[str] | None = "4d7a9c1e6b52"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("auth_session", sa.Column("stage", sa.String(length=8), server_default="full", nullable=False))
    op.add_column("auth_session", sa.Column("factor_at", sa.DateTime(), nullable=True))
    op.add_column("user", sa.Column("totp_secret", sa.String(length=255), nullable=True))
    op.add_column("user", sa.Column("totp_enabled_at", sa.DateTime(), nullable=True))
    op.add_column("user", sa.Column("totp_last_step", sa.Integer(), nullable=True))
    op.add_column("instance", sa.Column("require_2fa", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("instance", sa.Column("trusted_days", sa.Integer(), server_default="30", nullable=False))
    op.create_table(
        "recovery_code",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("digest", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"], name=op.f("fk_recovery_code_user_id_user"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "digest", name=op.f("pk_recovery_code")),
    )
    op.create_table(
        "trusted_device",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("ip", sa.String(length=64), nullable=True),
        sa.Column("user_agent", sa.String(length=256), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"], name=op.f("fk_trusted_device_user_id_user"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trusted_device")),
    )
    op.create_index(op.f("ix_trusted_device_expires_at"), "trusted_device", ["expires_at"])
    op.create_index(op.f("ix_trusted_device_user_id"), "trusted_device", ["user_id"])


def downgrade() -> None:
    op.drop_table("trusted_device")
    op.drop_table("recovery_code")
    for table, columns in (
        ("instance", ("trusted_days", "require_2fa")),
        ("user", ("totp_last_step", "totp_enabled_at", "totp_secret")),
        ("auth_session", ("factor_at", "stage")),
    ):
        for column in columns:
            op.drop_column(table, column)
