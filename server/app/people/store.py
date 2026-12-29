"""Base des visages d'une instance : `state/people/people.db`, à part de l'index de la bibliothèque.

L'index se reconstruit en relisant les photos ; les groupes, les rattachements, les refus et les exclusions sont un
travail humain qui ne se retrouve pas. D'où un fichier à part, qu'on ne vide jamais, et sa copie dans l'atelier que
Syncthing partage avec le serveur (`Backup`), donc dans la sauvegarde du serveur.

SQL direct plutôt que les modèles de `app/db` : schéma versionné par `PRAGMA user_version`, et annulation par
déclencheurs (chaque modification inscrit elle-même le SQL qui la défait).
"""

from __future__ import annotations

import logging
import secrets
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path

from .. import fsutil

log = logging.getLogger("galadriel.people")

VERSION = 3
UNDO_DEPTH = 50
_ANY = "SELECT 1 FROM photo UNION ALL SELECT 1 FROM folder_detect LIMIT 1"
SCHEMA = """
CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);

-- Photo analysée. `pid`, `rel`, `size`, `mtime_ns` : où elle se trouve dans l'index ; `sig` : empreinte de l'image
-- seule, qui la fait reconnaître après un déplacement ; `checked` : « taille:date » du fichier déjà analysé.
-- `atelier` : clé d'une photo de l'atelier (`people/atelier.py`), NULL dans la bibliothèque ; `pid` vaut alors 0.
-- `detect` : détection réglée sur la photo (1 activée, 0 coupée), NULL si elle suit son dossier ; `muted` : coupée,
-- tout compte fait (`people/detection.py`). `checked` vide : pas encore analysée.
CREATE TABLE photo (
    id INTEGER PRIMARY KEY, pid INTEGER NOT NULL, rel TEXT NOT NULL, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
    sig TEXT NOT NULL, orientation INTEGER NOT NULL, checked TEXT NOT NULL, missing INTEGER NOT NULL DEFAULT 0,
    refused TEXT, atelier TEXT, detect INTEGER, muted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX photo_pid ON photo (pid);
CREATE INDEX photo_sig ON photo (sig);

CREATE TABLE person (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, key TEXT NOT NULL UNIQUE);

-- `state` : confirmed (par l'utilisateur), auto (rattaché par le moteur, à confirmer), sinon NULL. `guess` : personne à
-- qui un groupe sans personne ressemble. Le numéro affiché est `id`, jamais réutilisé.
CREATE TABLE grp (
    id INTEGER PRIMARY KEY AUTOINCREMENT, person INTEGER, state TEXT, guess INTEGER,
    CHECK ((person IS NULL) = (state IS NULL))
);
CREATE INDEX grp_person ON grp (person);

-- Visage. `grp` NULL : exclu (`excluded` 1, par l'utilisateur ; 2, détection coupée), ou pas encore regroupé.
-- Cadre normalisé dans l'image redressée.
CREATE TABLE face (
    id INTEGER PRIMARY KEY AUTOINCREMENT, photo INTEGER NOT NULL, x REAL NOT NULL, y REAL NOT NULL, w REAL NOT NULL,
    h REAL NOT NULL, score REAL NOT NULL, vector BLOB NOT NULL, grp INTEGER, excluded INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX face_photo ON face (photo);
CREATE INDEX face_grp ON face (grp);

-- « Ce n'est pas elle » : jamais reproposé. « Séparés » : les deux côtés d'une coupure ne sont jamais réunis.
CREATE TABLE refusal (face INTEGER NOT NULL, person INTEGER NOT NULL, PRIMARY KEY (face, person)) WITHOUT ROWID;
CREATE TABLE apart (
    cut INTEGER NOT NULL, face INTEGER NOT NULL, side INTEGER NOT NULL, PRIMARY KEY (cut, face)
) WITHOUT ROWID;

-- Noms écrits par nous dans les photos : seuls ceux-là peuvent en être retirés, jamais un tag posé à la main.
CREATE TABLE written (photo INTEGER NOT NULL, name TEXT NOT NULL, PRIMARY KEY (photo, name)) WITHOUT ROWID;

-- Photos de l'atelier à ne pas identifier (`<lot>/<nom>`), et lots où c'est le dernier choix (`<lot>/`).
CREATE TABLE skip (key TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE UNIQUE INDEX photo_atelier ON photo (atelier);

-- Détection réglée sur un dossier, par son identité (`Folder.uid`) ; sans ligne, il suit son parent.
CREATE TABLE folder_detect (uid TEXT PRIMARY KEY, off INTEGER NOT NULL) WITHOUT ROWID;

CREATE TABLE action (id INTEGER PRIMARY KEY AUTOINCREMENT, summary TEXT NOT NULL);
CREATE TABLE undo (seq INTEGER PRIMARY KEY AUTOINCREMENT, action INTEGER NOT NULL, sql TEXT NOT NULL);
"""
# Passage à la version suivante d'une base existante, par version de départ.
UPGRADES = {
    1: "ALTER TABLE photo ADD COLUMN atelier TEXT; CREATE UNIQUE INDEX photo_atelier ON photo (atelier);"
    " CREATE TABLE skip (key TEXT PRIMARY KEY) WITHOUT ROWID;",
    2: "ALTER TABLE photo ADD COLUMN detect INTEGER; ALTER TABLE photo ADD COLUMN muted INTEGER NOT NULL DEFAULT 0;"
    " CREATE TABLE folder_detect (uid TEXT PRIMARY KEY, off INTEGER NOT NULL) WITHOUT ROWID;",
}
# Tables dont les modifications s'annulent, et leurs colonnes.
UNDOABLE = {
    "person": ("id", "name", "key"),
    "grp": ("id", "person", "state", "guess"),
    "face": ("id", "grp", "excluded"),
    "refusal": ("face", "person"),
    "apart": ("cut", "face", "side"),
    "photo": ("id", "detect", "muted"),
    "folder_detect": ("uid", "off"),
}
KEYS = {"refusal": ("face", "person"), "apart": ("cut", "face"), "folder_detect": ("uid",)}
ADDED = {2: ("photo", "folder_detect")}  # déclencheurs à créer en quittant cette version


def _triggers(tables: Iterable[str] = tuple(UNDOABLE)) -> str:
    """Déclencheurs d'annulation : actifs seulement pendant une action (`meta.action`)."""
    out = []
    current = "(SELECT v FROM meta WHERE k = 'action')"
    for table in tables:
        cols = UNDOABLE[table]

        def values(row: str, names: tuple[str, ...], sep: str) -> str:
            return f" || '{sep}' || ".join(f"'{c} = ' || quote({row}.{c})" for c in names)

        keys = KEYS.get(table, ("id",))
        head = f"WHEN {current} IS NOT NULL BEGIN INSERT INTO undo (action, sql) VALUES ({current}, "
        rest = tuple(c for c in cols if c not in keys)
        if rest:
            changed = " OR ".join(f"old.{c} IS NOT new.{c}" for c in rest)
            out.append(
                f"CREATE TRIGGER undo_{table}_u AFTER UPDATE ON {table} "
                f"{head.replace('WHEN ', f'WHEN ({changed}) AND ', 1)}"
                f"'UPDATE {table} SET ' || {values('old', rest, ', ')} || ' WHERE ' || {values('old', keys, ' AND ')}"
                "); END;"
            )
        if table in ("face", "photo"):  # ni créés ni supprimés par une action
            continue
        inserted = " || ', ' || ".join(f"quote(old.{c})" for c in cols)
        out.append(
            f"CREATE TRIGGER undo_{table}_i AFTER INSERT ON {table} {head}"
            f"'DELETE FROM {table} WHERE ' || {values('new', keys, ' AND ')}); END;"
        )
        out.append(
            f"CREATE TRIGGER undo_{table}_d AFTER DELETE ON {table} {head}"
            f"'INSERT INTO {table} ({', '.join(cols)}) VALUES (' || {inserted} || ')'); END;"
        )
    return "\n".join(out)


class Store:
    """Une transaction à la fois. La base n'existe qu'à partir de la première écriture."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Transaction d'écriture ; la connexion est refermée après (Windows ne remplace pas un fichier ouvert)."""
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            try:
                c.row_factory = sqlite3.Row
                self._prepare(c)
                c.execute("BEGIN IMMEDIATE")
                try:
                    yield c
                except BaseException:
                    c.execute("ROLLBACK")
                    raise
                c.execute("COMMIT")
            finally:
                c.close()

    @staticmethod
    def _prepare(c: sqlite3.Connection) -> None:
        version = c.execute("PRAGMA user_version").fetchone()[0]
        if version == VERSION:
            return
        if version > VERSION:
            raise RuntimeError(f"base des visages d'une version plus récente ({version}) : mettre GalWin à jour")
        if version:
            for v in range(version, VERSION):
                c.executescript(
                    f"BEGIN; {UPGRADES[v]} {_triggers(ADDED.get(v, ()))} PRAGMA user_version = {v + 1}; COMMIT;"
                )
            return
        c.executescript(f"BEGIN; {SCHEMA} {_triggers()} PRAGMA user_version = {VERSION}; COMMIT;")
        c.execute("INSERT INTO meta VALUES ('uid', ?)", (secrets.token_hex(8),))

    @contextmanager
    def action(self, summary: str) -> Iterator[tuple[sqlite3.Connection, list[str]]]:
        """Une action de l'utilisateur, annulable d'un bloc. Son résumé peut être précisé en remplaçant le premier
        élément de la liste rendue."""
        with self.tx() as c:
            aid = c.execute("INSERT INTO action (summary) VALUES (?)", (summary,)).lastrowid
            c.execute("INSERT INTO meta VALUES ('action', ?)", (str(aid),))
            text = [summary]
            yield c, text
            c.execute("DELETE FROM meta WHERE k = 'action'")
            c.execute("UPDATE action SET summary = ? WHERE id = ?", (text[0], aid))
            c.execute("DELETE FROM undo WHERE action <= ?", (aid - UNDO_DEPTH,))
            c.execute("DELETE FROM action WHERE id <= ?", (aid - UNDO_DEPTH,))

    @staticmethod
    def last_action(c: sqlite3.Connection) -> sqlite3.Row | None:
        return c.execute("SELECT id, summary FROM action ORDER BY id DESC LIMIT 1").fetchone()

    def undo(self, action: int | None = None) -> str | None:
        """Défait la dernière action ; rend son résumé, None s'il n'y a rien à annuler (ou si ce n'est pas `action`)."""
        with self.tx() as c:
            last = self.last_action(c)
            if last is None or action not in (None, last["id"]):
                return None
            for row in c.execute("SELECT sql FROM undo WHERE action = ? ORDER BY seq DESC", (last["id"],)).fetchall():
                c.execute(row["sql"])
            c.execute("DELETE FROM undo WHERE action = ?", (last["id"],))
            c.execute("DELETE FROM action WHERE id = ?", (last["id"],))
            # Un groupe ou une personne disparu depuis (détection coupée par un déplacement) : à regrouper.
            c.execute("UPDATE grp SET person = NULL, state = NULL WHERE person NOT IN (SELECT id FROM person)")
            c.execute("UPDATE grp SET guess = NULL WHERE guess NOT IN (SELECT id FROM person)")
            c.execute("UPDATE face SET grp = NULL WHERE grp NOT IN (SELECT id FROM grp)")
            return last["summary"]

    @staticmethod
    def forget_actions(c: sqlite3.Connection) -> None:
        """De nouveaux visages ont rejoint les groupes : les actions d'avant ne se défont plus proprement."""
        c.execute("DELETE FROM undo")
        c.execute("DELETE FROM action")

    def empty(self) -> bool:
        """Vrai si rien n'a été analysé ni réglé ici (sans créer la base)."""
        if not self.path.is_file():
            return True
        with self.tx() as c:
            return c.execute(_ANY).fetchone() is None


class Backup:
    """Copie de la base dans l'atelier, que Syncthing partage avec le serveur. Écrite par ce PC seulement, d'un bloc ;
    le serveur la garde sans s'en servir. Un PC réinstallé, dont la base est vide, la reprend."""

    NAME = "people.db"

    def __init__(self, store: Store, folder: Path, delay: float = 20.0):
        self.store, self.folder, self.delay = store, folder, delay
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()
        self.error: str | None = None

    @property
    def path(self) -> Path:
        return self.folder / self.NAME

    def stale(self) -> bool:
        """La copie manque ou date d'avant le dernier changement (arrêt brutal)."""
        return not self.path.is_file() or self.path.stat().st_mtime < self.store.path.stat().st_mtime

    def soon(self) -> None:
        """La base a changé : copie dans quelques secondes, une seule pour plusieurs changements rapprochés."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(self.delay, self.flush)
            self._timer.daemon = True
            self._timer.start()

    def flush(self) -> None:
        """Fait la copie en attente, s'il y en a une."""
        with self._lock:
            if self._timer is None:
                return
            self._timer.cancel()
            self._timer = None
            try:
                self._write()
                self.error = None
            except (OSError, sqlite3.Error) as e:
                log.exception("copie de la base des visages en échec")
                self.error = str(e)

    def _write(self) -> None:
        with self.store.tx() as c:
            if c.execute(_ANY).fetchone() is None:
                return  # rien à garder, et surtout rien à remplacer
            uid = c.execute("SELECT v FROM meta WHERE k = 'uid'").fetchone()[0]
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.folder / f".{self.NAME}.tmp"  # `.*.tmp` : jamais envoyé par Syncthing
        fsutil.unlink(tmp, missing_ok=True)
        c = sqlite3.connect(self.store.path, timeout=30, isolation_level=None)
        try:
            c.execute("VACUUM INTO ?", (str(tmp),))
        finally:
            c.close()
        other = _uid(self.path)
        if self.path.is_file() and other != uid:
            # Copie d'une autre base (ce PC a commencé avant de l'avoir reçue) : gardée à côté, jamais écrasée.
            kept = self.folder / f"people-{other or secrets.token_hex(4)}.db"
            if not kept.exists():
                fsutil.rename(self.path, kept)
                log.warning("copie de la base des visages d'un autre poste gardée : %s", kept.name)
        fsutil.replace(tmp, self.path)

    def restore(self) -> bool:
        """Reprend la copie si rien n'a encore été analysé ici ; vrai si c'est fait."""
        if not self.path.is_file() or not self.store.empty():
            return False
        if _uid(self.path) is None:
            return False  # pas (encore) une base entière
        with self.store._lock:
            self.store.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.store.path.with_suffix(".tmp")
            tmp.write_bytes(self.path.read_bytes())
            fsutil.replace(tmp, self.store.path)
        log.info("base des visages reprise de la copie de l'atelier")
        return True


def _uid(path: Path) -> str | None:
    """Identifiant de la base copiée dans `path`, None si le fichier n'est pas une base des visages."""
    if not path.is_file():
        return None
    try:
        c = sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro&immutable=1", uri=True)
        try:
            row = c.execute("SELECT v FROM meta WHERE k = 'uid'").fetchone()
            return row[0] if row else None
        finally:
            c.close()
    except sqlite3.Error:
        return None
