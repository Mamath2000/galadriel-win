"""Migrations Alembic : un arbre par schéma (`core/`, `geo/`, `instance/`), sans alembic.ini.

Le moteur et les métadonnées du schéma sont fournis par `app.db.alembic_config` ; l'`env.py` de chaque arbre appelle
`run()`.
"""

from __future__ import annotations


def run() -> None:
    from alembic import context
    from sqlalchemy import create_engine

    config = context.config
    target_metadata = config.attributes["metadata"]

    if context.is_offline_mode():
        context.configure(
            url=config.get_main_option("sqlalchemy.url"),
            target_metadata=target_metadata,
            literal_binds=True,
            render_as_batch=True,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
        return

    engine = config.attributes.get("engine") or create_engine(config.get_main_option("sqlalchemy.url"))
    with engine.connect() as connection:
        sqlite = connection.dialect.name == "sqlite"
        if sqlite:
            # Changer une contrainte sur SQLite recrée la table : supprimer l'ancienne viderait celles qui la désignent
            # (ON DELETE CASCADE). Sans effet dans une transaction, donc réglé avant.
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.commit()
        try:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                # Mode « batch » : ALTER TABLE émulé sur SQLite, ALTER classique sur PostgreSQL.
                render_as_batch=True,
                compare_type=True,
            )
            with context.begin_transaction():
                context.run_migrations()
                if sqlite and (broken := connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()):
                    raise RuntimeError(f"migration annulée : clés étrangères rompues {broken[:5]}")
        finally:
            if sqlite:  # la connexion retourne au moteur, qui la sert ensuite à l'application
                connection.rollback()
                connection.exec_driver_sql("PRAGMA foreign_keys=ON")
                connection.commit()
