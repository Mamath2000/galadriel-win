"""Empreintes des photos d'une instance : `state/duplicates/prints.db`. Reconstructible (un scan la refait), donc ni
copiée ni sauvegardée.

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
SCHEMA = """
-- `v` NULL : image unie ou illisible, comparée à rien.
CREATE TABLE print (sig TEXT PRIMARY KEY, v BLOB);
-- Photo de la bibliothèque (`Photo.id`) ou de l'atelier (`<lot>/<nom>`) ; `stamp` : « taille:date » du fichier lu.
CREATE TABLE library (pid INTEGER PRIMARY KEY, rel TEXT NOT NULL, stamp TEXT NOT NULL, sig TEXT NOT NULL);
CREATE TABLE atelier (key TEXT PRIMARY KEY, stamp TEXT NOT NULL, sig TEXT NOT NULL);
"""


class Store:
    """Une transaction à la fois. La base n'existe qu'à partir du premier scan qui calcule les empreintes."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()

    def exists(self) -> bool:
        return self.path.is_file()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            try:
                if c.execute("PRAGMA user_version").fetchone()[0] != VERSION:
                    # autre version (autre modèle, par exemple) : tout est à refaire
                    c.executescript(
                        "BEGIN; DROP TABLE IF EXISTS print; DROP TABLE IF EXISTS library; DROP TABLE IF EXISTS atelier;"
                        f"{SCHEMA} PRAGMA user_version = {VERSION}; COMMIT;"
                    )
                c.execute("BEGIN IMMEDIATE")
                try:
                    yield c
                except BaseException:
                    c.execute("ROLLBACK")
                    raise
                c.execute("COMMIT")
            finally:
                c.close()  # Windows ne remplace ni ne supprime un fichier ouvert
