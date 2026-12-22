"""association du téléphone par code, partages créés depuis le téléphone (homelab#471)

Revision ID: c47a1e9b30d5
Revises: 8d2f4b6a9c13
Create Date: 2026-12-17 20:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c47a1e9b30d5"
down_revision: str | Sequence[str] | None = "8d2f4b6a9c13"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "sync_pairing",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("instance_id", sa.String(length=32), nullable=False),
        sa.Column("code", sa.String(length=7), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("error", sa.String(length=32), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"], ["user.id"], name=op.f("fk_sync_pairing_user_id_user"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_sync_pairing")),
    )
    op.create_index(op.f("ix_sync_pairing_instance_id"), "sync_pairing", ["instance_id"])
    op.add_column("sync_device", sa.Column("error", sa.String(length=300), nullable=True))
    op.add_column("sync_folder", sa.Column("removed_at", sa.DateTime(), nullable=True))
    op.add_column("sync_folder", sa.Column("remote_id", sa.String(length=128), server_default="", nullable=False))
    # les dossiers créés depuis Galadriel gardent leur identifiant Syncthing : rien à refaire sur le téléphone
    op.execute("UPDATE sync_folder SET remote_id = 'galadriel.' || instance_id || '.' || id")
    op.create_index(op.f("ix_sync_folder_remote_id"), "sync_folder", ["remote_id"], unique=True)


def downgrade() -> None:
    op.drop_index(op.f("ix_sync_folder_remote_id"), table_name="sync_folder")
    op.drop_column("sync_folder", "remote_id")
    op.drop_column("sync_folder", "removed_at")
    op.drop_column("sync_device", "error")
    op.drop_index(op.f("ix_sync_pairing_instance_id"), table_name="sync_pairing")
    op.drop_table("sync_pairing")
