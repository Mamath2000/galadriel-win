"""rôles propriétaire, opérateur, lecteur (homelab#460)

Revision ID: 7b3e02c4d9a1
Revises: 142aa63f007a
Create Date: 2026-12-16 00:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7b3e02c4d9a1"
down_revision: str | Sequence[str] | None = "142aa63f007a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = (
    "id, username, email, name, instance_id, profile, password_hash, must_change_password, created_at, last_login_at"
)


def _recreate(profiles: tuple[str, ...], profile: str) -> None:
    """Recrée la table des comptes avec d'autres rôles (SQLite ne sait pas changer un CHECK). Les clés étrangères sont
    suspendues pendant les migrations : les sessions, liens et e-mails des comptes restent."""
    conn = op.get_bind()
    # Plus grand numéro déjà donné, comptes supprimés compris : un numéro n'est jamais réattribué.
    last = conn.execute(sa.text("SELECT seq FROM sqlite_sequence WHERE name = 'user'")).scalar()
    op.create_table(
        "user_new",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=True),
        sa.Column("instance_id", sa.String(length=32), nullable=False),
        sa.Column(
            "profile",
            sa.Enum(*profiles, name="user_profile", native_enum=False, create_constraint=True, length=16),
            nullable=False,
        ),
        sa.Column("password_hash", sa.String(length=255), nullable=True),
        sa.Column("must_change_password", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.text("(CURRENT_TIMESTAMP)"), nullable=False),
        sa.Column("last_login_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["instance_id"], ["instance.id"], name=op.f("fk_user_instance_id_instance"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user")),
        sa.UniqueConstraint("email", name=op.f("uq_user_email")),
        sa.UniqueConstraint("username", name=op.f("uq_user_username")),
        sqlite_autoincrement=True,
    )
    op.execute(f'INSERT INTO user_new ({COLUMNS}) SELECT {COLUMNS.replace("profile", profile)} FROM "user"')
    op.drop_table("user")
    op.rename_table("user_new", "user")
    op.create_index(op.f("ix_user_instance_id"), "user", ["instance_id"], unique=False)
    if last is not None:
        conn.execute(sa.text("DELETE FROM sqlite_sequence WHERE name = 'user'"))
        conn.execute(sa.text("INSERT INTO sqlite_sequence (name, seq) VALUES ('user', :last)"), {"last": last})


def upgrade() -> None:
    _recreate(("owner", "operator", "reader"), "CASE profile WHEN 'admin' THEN 'owner' ELSE 'reader' END")


def downgrade() -> None:
    _recreate(("admin", "viewer"), "CASE profile WHEN 'owner' THEN 'admin' ELSE 'viewer' END")
