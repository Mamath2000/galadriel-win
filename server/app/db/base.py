"""Ce que partagent les trois schémas (commun, GeoNames, instance) : conventions de nommage et énumérations portables.

Chaque schéma a sa propre classe de base, donc ses propres métadonnées : une table n'existe que dans sa base.
"""

from __future__ import annotations

import enum

from sqlalchemy import Enum, MetaData

# Noms de contraintes déterministes : indispensables pour que les migrations Alembic marchent pareil partout.
NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def metadata() -> MetaData:
    return MetaData(naming_convention=NAMING)


def enum_type(cls: type[enum.Enum], name: str) -> Enum:
    """Énumération en VARCHAR + CHECK (`native_enum=False`) : identique sur SQLite et PostgreSQL."""
    return Enum(
        cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=16,
        values_callable=lambda e: [m.value for m in e],
    )
