"""Accès aux bases : moteur, sessions et migrations Alembic.

Trois schémas, chacun dans sa base et avec son arbre de migrations (`migrations/<schéma>/`) : `core` (base commune :
registre des instances, comptes, sessions), `geo` (lieux GeoNames, communs) et `instance` (index d'une bibliothèque).
SQLite par défaut ; le code n'utilise aucune fonction propre à SQLite et reste portable vers PostgreSQL.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.util import CommandError
from sqlalchemy import Engine, MetaData, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from .core import CoreBase
from .geo import GeoBase
from .models import Base

MIGRATIONS = Path(__file__).parent / "migrations"
SCHEMAS: dict[str, MetaData] = {"core": CoreBase.metadata, "geo": GeoBase.metadata, "instance": Base.metadata}


def make_engine(url: str) -> Engine:
    u = make_url(url)
    if u.get_backend_name() == "sqlite" and u.database and u.database != ":memory:":
        Path(u.database).parent.mkdir(parents=True, exist_ok=True)
    # `hide_parameters` : une erreur SQL journalisée ne montre pas les valeurs (jeton d'un lien de partage, homelab#520)
    engine = create_engine(url, hide_parameters=True)
    if engine.dialect.name == "sqlite":
        # Réglages de connexion (pas des fonctions SQL) : clés étrangères appliquées, lectures pendant les écritures.
        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.close()

    return engine


def alembic_config(engine: Engine, schema: str = "instance") -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS / schema))
    cfg.set_main_option("file_template", "%%(year)d%%(month).2d%%(day).2d_%%(rev)s_%%(slug)s")
    cfg.set_main_option("sqlalchemy.url", engine.url.render_as_string(hide_password=False).replace("%", "%%"))
    cfg.attributes["engine"] = engine
    cfg.attributes["metadata"] = SCHEMAS[schema]
    return cfg


@contextmanager
def _exclusive(f) -> Iterator[None]:
    """Verrou exclusif sur un fichier ouvert, bloquant jusqu'à l'obtention ; relâché à la sortie.

    `fcntl.flock` sous Linux et macOS, `msvcrt.locking` sous Windows (GalWin, homelab#505) : même effet, un seul
    processus à la fois dans la section."""
    if sys.platform == "win32":
        import msvcrt

        f.seek(0)
        while True:  # LK_LOCK abandonne après 10 s : on réessaie jusqu'à l'obtention
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
                break
            except OSError:
                continue
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def sqlite_url(path: Path) -> str:
    return f"sqlite:///{path}"


class Database:
    def __init__(self, url: str, schema: str = "instance"):
        if schema not in SCHEMAS:
            raise ValueError(f"schéma inconnu : {schema}")
        self.schema = schema
        self.engine = make_engine(url)
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)

    @property
    def alembic(self) -> Config:
        return alembic_config(self.engine, self.schema)

    def upgrade(self, revision: str = "head", *, lock: Path | None = None) -> None:
        """Applique les migrations. `lock` : fichier verrouillé pendant ce temps, pour une base que plusieurs processus
        (Galadriel, console, commande) peuvent ouvrir en même temps."""
        if lock is not None:
            lock.parent.mkdir(parents=True, exist_ok=True)
            with lock.open("a") as f, _exclusive(f):
                return self.upgrade(revision)
        try:
            command.upgrade(self.alembic, revision)
        except CommandError as e:
            if "Can't locate revision" not in str(e):
                raise
            # Migration initiale régénérée (schéma non publié) : la base locale porte une révision qui n'existe plus.
            raise RuntimeError(
                f"{e} : base « {self.schema} » créée avant la régénération de sa migration initiale ; "
                "recréer la base (make db-reset)"
            ) from None

    def downgrade(self, revision: str = "base") -> None:
        command.downgrade(self.alembic, revision)

    def reset(self) -> None:
        """Supprime toutes les tables (quel que soit le schéma en place, par réflexion) puis applique les migrations.

        Tant que l'application n'est pas publiée, la migration initiale est régénérée plutôt que complétée : une base
        de développement se recrée avec `reset` (ou `rebuild` pour garder albums et favoris).
        """
        meta = MetaData()
        meta.reflect(self.engine)
        meta.drop_all(self.engine)
        self.upgrade()

    def check(self) -> None:
        """Lève une erreur si les modèles et les migrations divergent (migration manquante)."""
        command.check(self.alembic)

    def revision(self, message: str) -> None:
        command.revision(self.alembic, message=message, autogenerate=True)

    @contextmanager
    def session(self) -> Iterator[Session]:
        """Session transactionnelle : commit en sortie, rollback sur exception."""
        with self._sessions() as s, s.begin():
            yield s

    def dispose(self) -> None:
        self.engine.dispose()


__all__ = ["SCHEMAS", "Base", "CoreBase", "Database", "GeoBase", "make_engine", "sqlite_url"]
