"""plus de périmètre par compte : un lecteur voit toute la bibliothèque (homelab#460)

Revision ID: c84d1f60ae27
Revises: 5c1e7a90b3d2
Create Date: 2026-12-16 00:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c84d1f60ae27"
down_revision: str | Sequence[str] | None = "5c1e7a90b3d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index(op.f("ix_user_scope_user_id"), table_name="user_scope")
    op.drop_table("user_scope")


def downgrade() -> None:
    op.create_table(
        "user_scope",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("folder_id", sa.Integer(), nullable=True),
        sa.Column("tag_id", sa.Integer(), nullable=True),
        sa.CheckConstraint("(folder_id IS NULL) <> (tag_id IS NULL)", name=op.f("ck_user_scope_folder_xor_tag")),
        sa.ForeignKeyConstraint(
            ["folder_id"], ["folder.id"], name=op.f("fk_user_scope_folder_id_folder"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["tag_id"], ["tag.id"], name=op.f("fk_user_scope_tag_id_tag"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_scope")),
        sa.UniqueConstraint("user_id", "folder_id", name="uq_user_scope_user_folder"),
        sa.UniqueConstraint("user_id", "tag_id", name="uq_user_scope_user_tag"),
    )
    op.create_index(op.f("ix_user_scope_user_id"), "user_scope", ["user_id"], unique=False)
