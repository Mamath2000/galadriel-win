"""Sauvegarde PBS (homelab#462) : ce que Galadriel prépare pour Homelab Manager, qui pilote l'envoi.

Homelab Manager (plugin « Galadriel ») enchaîne, pour chaque instance, depuis le conteneur :

1. `python -m app.console instances --json` : les instances et ce qu'il faut envoyer de chacune ;
2. `python -m app.console backup-prepare --instance <id>` : **gel des écritures**, puis instantané de la base et export
   JSON des albums et favoris dans `state/snapshot/` ;
3. l'envoi des dossiers par `proxmox-backup-client` (hors de Galadriel) ;
4. `python -m app.console backup-release --instance <id>`, même si l'envoi a échoué.

Le gel passe par deux fichiers dans `state/backup/`, car la commande et le serveur sont deux processus : la commande
dépose une **demande** (avec son échéance), le serveur (`FreezeWatcher`) prend le verrou d'écriture de la bibliothèque,
attend la fin d'un scan ou d'une exécution du plan, puis dépose un **accusé** ; il garde le verrou jusqu'au retrait
de la demande ou à son échéance (2 heures par défaut : une sauvegarde interrompue ne gèle jamais une instance pour
de bon).
Pendant le gel, la consultation continue et les écritures répondent 503 `backup_in_progress`.

Pourquoi geler : une opération sur les fichiers déplace par lien dur puis suppression ; un parcours qui passerait entre
les deux pourrait ne voir la photo nulle part. La base commune, elle, se copie sans gel (`snapshot_core`).
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import fsutil
from .config import Roots
from .db import Database, sqlite_url
from .db import backup as db_backup
from .instance import InstancePaths

log = logging.getLogger("galadriel.backup")

FREEZE_HOURS = 2.0  # échéance d'une demande de gel : au-delà, l'instance se dégèle d'elle-même
POLL_SECONDS = 1.0

# Ce qui part vers PBS, relatif au dossier de l'instance ; et ce qui se reconstruit, donc n'y part pas.
INCLUDE = ["library", "state"]
# L'atelier d'avant homelab#507, s'il n'a pas pu être déplacé dans la boîte d'arrivée (`InstancePaths.migrate_atelier`).
FORMER_ATELIER = "atelier"
# La boîte d'arrivée est hors du dossier de l'instance (`inbox/<id>`, homelab#471) : chemin à part,
# sans gel (Syncthing y écrit à tout moment) ; ses fichiers en cours de réception n'y partent pas.
# Elle contient l'atelier (`inbox/<id>/.atelier`, homelab#507), que le PC GalWin modifie lui aussi à tout moment.
INBOX_EXCLUDE = [".syncthing.*.tmp", "~syncthing~*.tmp", ".stversions"]
EXCLUDE = [
    "state/thumbs",
    "state/library-previews",
    "state/atelier-previews",
    "state/galadriel.db",  # la base vivante : c'est son instantané qui part (state/snapshot/)
    "state/galadriel.db-wal",
    "state/galadriel.db-shm",
    "state/galadriel.lock",
    "state/backup",
]


class BackupError(RuntimeError):
    pass


def now() -> datetime:
    return datetime.now(UTC)


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    fsutil.replace(tmp, path)


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class Freeze:
    """Les deux fichiers du gel d'une instance : demande (commande) et accusé (serveur)."""

    def __init__(self, paths: InstancePaths):
        self.dir = paths.state / "backup"
        self.request = self.dir / "freeze-request.json"
        self.held = self.dir / "freeze-held.json"

    def ask(self, hours: float = FREEZE_HOURS) -> None:
        _write_json(
            self.request, {"asked_at": now().isoformat(), "expires_at": (now() + timedelta(hours=hours)).isoformat()}
        )

    def requested(self) -> bool:
        """Une demande en cours et pas échue."""
        data = _read_json(self.request)
        if data is None:
            return False
        try:
            return datetime.fromisoformat(data["expires_at"]) > now()
        except (KeyError, ValueError):
            return False

    def is_held(self) -> bool:
        return self.held.exists()

    def drop(self) -> None:
        self.request.unlink(missing_ok=True)


class FreezeWatcher:
    """Dans le serveur : regarde les demandes de gel de toutes les instances ouvertes et les sert, une à la fois par
    instance, chacune dans son fil (attendre la fin d'un scan chez l'une ne retarde pas les autres)."""

    def __init__(self, served: Callable[[], list], interval: float = POLL_SECONDS):
        self.served = served  # () -> list[Instance]
        self.interval = interval
        self._holding: set[str] = set()
        self._guard = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="galadriel-freeze", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.poll()
            except Exception:  # noqa: BLE001 - le guet continue quoi qu'il arrive
                log.exception("gel des sauvegardes : guet en erreur")

    def poll(self) -> None:
        for instance in self.served():
            freeze = Freeze(instance.paths)
            if not freeze.requested():
                if freeze.is_held() and instance.id not in self._holding:
                    freeze.held.unlink(missing_ok=True)  # accusé d'un processus arrêté pendant un gel
                continue
            with self._guard:
                if instance.id in self._holding:
                    continue
                self._holding.add(instance.id)
            threading.Thread(
                target=self._hold, args=(instance, freeze), name=f"freeze-{instance.id}", daemon=True
            ).start()

    def _hold(self, instance, freeze: Freeze) -> None:
        try:
            instance.frozen = True  # les requêtes d'écriture sont refusées dès maintenant ; le verrou suit
            with instance.write_lock:  # attend la fin d'un scan, d'une opération ou d'une exécution du plan
                if freeze.requested():
                    _write_json(freeze.held, {"held_at": now().isoformat(), "pid": os.getpid()})
                    log.info("instance %s gelée pour sa sauvegarde", instance.id)
                    while freeze.requested() and not self._stop.is_set():
                        time.sleep(self.interval / 4)
                freeze.held.unlink(missing_ok=True)
        finally:
            instance.frozen = False
            with self._guard:
                self._holding.discard(instance.id)
            log.info("instance %s dégelée", instance.id)


def _sqlite_copy(source: Path, target: Path) -> None:
    """Copie cohérente d'une base SQLite en service (API de sauvegarde de SQLite), écrite à côté puis renommée."""
    if not source.is_file():
        raise BackupError(f"base absente : {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.unlink(missing_ok=True)
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    fsutil.replace(tmp, target)


def prepare(paths: InstancePaths, *, wait: float = 1800.0, hours: float = FREEZE_HOURS, idle: bool = False) -> dict:
    """Gèle l'instance (attend l'accusé du serveur), puis écrit l'instantané de sa base et l'export JSON dans
    `state/snapshot/`. Sans accusé dans `wait` secondes : la demande est retirée et `BackupError` levée."""
    freeze = Freeze(paths)
    freeze.ask(hours)
    if idle:  # instance désactivée : le serveur ne l'ouvre pas, personne n'y écrit et personne n'accuserait le gel
        _write_json(freeze.held, {"held_at": now().isoformat(), "pid": os.getpid()})
    deadline = time.monotonic() + wait
    while not freeze.is_held():
        if time.monotonic() > deadline:
            freeze.drop()
            raise BackupError("le serveur n'a pas gelé l'instance (Galadriel arrêté, ou un scan trop long)")
        time.sleep(0.2)
    try:
        snap = paths.state / "snapshot"
        _sqlite_copy(paths.database, snap / "galadriel.db")
        db = Database(sqlite_url(snap / "galadriel.db"), "instance")
        try:
            db_backup.export_file(db, snap / "albums-favoris.json")
        finally:
            db.dispose()
        return {"snapshot": str(snap), "frozen": True}
    except BaseException:
        freeze.drop()
        raise


def release(paths: InstancePaths, *, wait: float = 30.0) -> None:
    """Retire la demande ; attend que le serveur ait rendu le verrou (sans erreur s'il est déjà libre)."""
    freeze = Freeze(paths)
    freeze.drop()
    deadline = time.monotonic() + wait
    while freeze.is_held() and time.monotonic() < deadline:
        time.sleep(0.2)


def snapshot_core(core_db: Path) -> Path:
    """Instantané de la base commune (comptes, instances, gestionnaires, file des e-mails), sans gel."""
    target = core_db.parent / "snapshot" / core_db.name
    _sqlite_copy(core_db, target)
    return target


def describe(roots: Roots, records) -> list[dict]:
    """Pour le plugin : chaque instance et ce qu'il faut envoyer. Le conteneur de l'agent ne voit pas les mêmes chemins
    absolus : le premier segment nomme la racine (`instances`, `inbox`, `archives`), à lui de savoir où elle est."""
    out = []
    for r in records:
        # la boîte d'arrivée (homelab#471) et, si elle a sa propre racine, l'archive
        extra = [{"path": f"inbox/{r.id}", "exclude": INBOX_EXCLUDE}]
        include = list(INCLUDE)
        if roots.archives is None:
            include.append("archive")
        else:
            extra.append({"path": f"archives/{r.id}", "exclude": []})
        if (roots.instances / r.id / FORMER_ATELIER).is_dir():
            include.append(FORMER_ATELIER)
        out.append(
            {
                "id": r.id,
                "name": r.name,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "group": f"galadriel-{r.id}",
                "root": f"instances/{r.id}",
                "include": include,
                "exclude": EXCLUDE,
                "extra": extra,  # en plus de `root`
            }
        )
    return out


def check_restore(root: Path) -> dict:
    """Vérifie une instance restaurée dans `root` (le dossier qui contient `library/`, `state/`…) : intégrité de
    l'instantané de la base, chaque photo indexée présente avec sa taille, RAW associés présents, export JSON lisible.
    Ne modifie rien."""
    problems: list[str] = []
    snap = root / "state" / "snapshot" / "galadriel.db"
    photos = missing = wrong_size = raws = 0
    if not snap.is_file():
        return {"ok": False, "problems": ["instantané de la base absent (state/snapshot/galadriel.db)"]}
    con = sqlite3.connect(f"file:{snap}?mode=ro", uri=True)
    try:
        status = con.execute("PRAGMA integrity_check").fetchone()[0]
        if status != "ok":
            problems.append(f"base : {status}")
        library = (root / "library").resolve()
        for rel, size, raw in con.execute("SELECT rel_path, size, raw_path FROM photo"):
            photos += 1
            path = (library / rel).resolve()
            if not path.is_relative_to(library) or not path.is_file():
                missing += 1
                if missing <= 20:
                    problems.append(f"photo absente : {rel}")
                continue
            if path.stat().st_size != size:
                wrong_size += 1
                if wrong_size <= 20:
                    problems.append(f"taille différente : {rel}")
            if raw:
                raws += 1
                if not (library / raw).is_file():
                    problems.append(f"RAW absent : {raw}")
    finally:
        con.close()
    export = root / "state" / "snapshot" / "albums-favoris.json"
    if _read_json(export) is None:
        problems.append("export des albums et favoris absent ou illisible")
    return {
        "ok": not problems,
        "photos": photos,
        "missing": missing,
        "wrong_size": wrong_size,
        "raws": raws,
        "problems": problems,
    }
