"""Doublons d'une instance, deux bases dans `state/duplicates/` : `prints.db`, les empreintes, reconstructible (un
scan la refait) ; `refused.db`, les paires refusées par l'utilisateur, jamais effacées par le programme.

Une empreinte est rangée sous l'image seule (`people.engine.fingerprint`) : taguer, renommer ou déplacer une photo ne la
fait pas recalculer.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

VERSION = 1
REFUSED = """
-- « Pas un doublon » : deux images (`print.sig`, dans l'ordre), quels que soient leurs noms.
CREATE TABLE refused (a TEXT NOT NULL, b TEXT NOT NULL, PRIMARY KEY (a, b)) WITHOUT ROWID;
"""
SCHEMA = """
-- `v` NULL : image unie ou illisible, comparée à rien.
CREATE TABLE print (sig TEXT PRIMARY KEY, v BLOB);
-- Photo de la bibliothèque (`Photo.id`) ou de l'atelier (`<lot>/<nom>`) ; `stamp` : « taille:date » du fichier lu.
CREATE TABLE library (pid INTEGER PRIMARY KEY, rel TEXT NOT NULL, stamp TEXT NOT NULL, sig TEXT NOT NULL);
CREATE TABLE atelier (key TEXT PRIMARY KEY, stamp TEXT NOT NULL, sig TEXT NOT NULL);
"""


class Store:
    """Une transaction à la fois. `reset` : une base d'une autre version est refaite (empreintes d'un autre modèle) ;
    sinon elle est refusée, telle quelle."""

    def __init__(self, path: Path, schema: str = SCHEMA, *, reset: bool = True):
        self.path, self.schema, self.reset = path, schema, reset
        self._lock = threading.RLock()

    def exists(self) -> bool:
        return self.path.is_file()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            try:
                version = c.execute("PRAGMA user_version").fetchone()[0]
                if version != VERSION:
                    if version and not self.reset:
                        raise RuntimeError(f"{self.path.name} vient d'une autre version de GalWin")
                    names = [n for (n,) in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
                    drops = "".join(f"DROP TABLE {n};" for n in names)
                    c.executescript(f"BEGIN; {drops} {self.schema} PRAGMA user_version = {VERSION}; COMMIT;")
                c.execute("BEGIN IMMEDIATE")
                try:
                    yield c
                except BaseException:
                    c.execute("ROLLBACK")
                    raise
                c.execute("COMMIT")
            finally:
                c.close()  # Windows ne remplace ni ne supprime un fichier ouvert
