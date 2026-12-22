"""identifiant public des partages (homelab#459)

Revision ID: 5c1e7a90b3d2
Revises: d0d07b462d07
Create Date: 2026-12-15 20:00:00.000000

"""

import secrets
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5c1e7a90b3d2"
down_revision: str | Sequence[str] | None = "d0d07b462d07"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Pas de mode batch : il recrée la table, et sa suppression viderait share_scope et share_user (ON DELETE CASCADE).
    op.add_column("share", sa.Column("uid", sa.String(length=16), nullable=False, server_default=""))
    share = sa.table("share", sa.column("id", sa.Integer), sa.column("uid", sa.String))
    conn = op.get_bind()
    for row in conn.execute(sa.select(share.c.id)).all():
        conn.execute(share.update().where(share.c.id == row.id).values(uid=secrets.token_hex(8)))
    op.create_index(op.f("ix_share_uid"), "share", ["uid"], unique=True)


def downgrade() -> None:
    op.drop_index(op.f("ix_share_uid"), table_name="share")
    op.drop_column("share", "uid")
