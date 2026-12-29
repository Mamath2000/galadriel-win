"""Une instance : la photothèque d'une personne ou d'une famille (homelab#416, #456).

Ce que l'application construisait une seule fois pour LA bibliothèque est regroupé ici : chemins, base, verrou
d'écriture, scan, opérations sur les fichiers, atelier, boîte d'arrivée. Deux instances ne partagent rien de tout cela.
Chaque instance vit dans `GALADRIEL_INSTANCES/<id>/` avec sa base ; toutes sont créées par la console (pas
d'instance par défaut, `registry.py`). Un processus les sert toutes, chacune avec sa propre application (`hub.py`,
homelab#459).

Règle : un chemin de fichier d'une instance se lit dans `InstancePaths`, jamais dans `Settings` directement.
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass, replace
from pathlib import Path

from .atelier import Atelier
from .atelier.execute import PlanRun
from .atelier.inbox import Inbox
from .atelier.previews import Previews
from .atelier.transfer import Transfer
from .config import Roots
from .db import Database, sqlite_url
from .duplicates import Duplicates
from .geo.recent import RecentPlaces
from .library import Scanner
from .library.job import ScanJob, ScanSlots
from .library.ops import LibraryOps
from .library.trash import Trash
from .library.writer import write_lock
from .people import People

# Dossier de l'atelier dans la boîte d'arrivée de l'instance : caché, donc jamais pris pour un lot à analyser.
ATELIER_DIR = ".atelier"


@dataclass(frozen=True)
class InstancePaths:
    """Arborescence d'une instance. Tous ses chemins de fichiers en dérivent."""

    library: Path  # bibliothèque : arborescence de référence, indexée par la base
    # Boîte d'arrivée : scans et photos du téléphone reçus. Hors du dossier de l'instance, sous `GALADRIEL_INBOX`
    # (homelab#471) : Syncthing monte ce seul parent et ne voit jamais une bibliothèque.
    inbox: Path
    # Atelier d'import : lots ouverts, JSON par photo, plan des groupes. Dans la boîte d'arrivée, dossier caché
    # `inbox/<id>/.atelier` (homelab#507) : Syncthing le voit (dossier partagé avec le PC GalWin), sans voir de
    # bibliothèque, et l'analyse de la boîte d'arrivée l'ignore (dossier caché).
    atelier: Path
    archive: Path  # originaux, RAW et JSON après export ; sa racine peut être un autre disque (`GALADRIEL_ARCHIVES`)
    state: Path  # miniatures, aperçus, lieux récents, sauvegardes JSON

    @property
    def thumbs(self) -> Path:
        return self.state / "thumbs"

    @property
    def library_previews(self) -> Path:
        return self.state / "library-previews"

    @property
    def trash(self) -> Path:
        """Miniatures de ce qui est dans la corbeille : celles des photos disparues ne se refont pas."""
        return self.state / "corbeille"

    @property
    def scan_report(self) -> Path:
        return self.state / "scan-report.json"

    @property
    def atelier_previews(self) -> Path:
        return self.state / "atelier-previews"

    @property
    def recent_places(self) -> Path:
        return self.state / "places.json"

    @property
    def people(self) -> Path:
        """Visages, groupes et personnes, et leurs vignettes : un travail humain, à part de l'index reconstructible."""
        return self.state / "people"

    @property
    def duplicates(self) -> Path:
        """Empreintes des photos, pour repérer les doublons (homelab#515) : se recalculent."""
        return self.state / "duplicates"

    @property
    def people_backup(self) -> Path:
        """Copie de la base des visages, dans le dossier que Syncthing partage avec le serveur : sauvegardée avec lui.
        Dossier caché : l'atelier l'ignore."""
        return self.atelier / ".personnes"

    @property
    def backups(self) -> Path:
        return self.state / "backups"

    @property
    def database(self) -> Path:
        """Base de l'instance : l'index de sa bibliothèque, ses albums, favoris, partages et journal."""
        return self.state / "galadriel.db"

    @property
    def root(self) -> Path:
        """Le dossier de l'instance (`instances/<id>/`) ; la boîte d'arrivée et l'archive n'y sont pas."""
        return self.state.parent

    @classmethod
    def under(cls, roots: Roots, instance_id: str) -> InstancePaths:
        """`<instances>/<id>/{library,state}`, `<archives>/<id>/`, et `<inbox>/<id>/`, qui contient l'atelier (même
        dossier, même système de fichiers : l'ouverture d'un lot reste un lien dur). Une surcharge par instance
        (`GALADRIEL_<DOSSIER>_<ID>`, posée par GalWin : dossier choisi à l'installation) l'emporte sur la racine."""
        base = roots.instances / instance_id
        inbox = inbox_override(instance_id) or roots.inbox / instance_id
        return cls(
            library=library_override(instance_id) or base / "library",
            inbox=inbox,
            atelier=atelier_override(instance_id) or inbox / ATELIER_DIR,
            archive=archive_override(instance_id)
            or (roots.archives / instance_id if roots.archives else base / "archive"),
            state=base / "state",
        )

    def create(self) -> None:
        for d in (self.library, self.inbox, self.atelier, self.archive, self.state):
            d.mkdir(parents=True, exist_ok=True)

    def migrate_atelier(self) -> InstancePaths:
        """Reprend l'atelier d'avant homelab#507 (`instances/<id>/atelier/`) : renommé d'un bloc en `self.atelier` si
        celui-ci n'existe pas ou est vide, jamais fusionné. Rend les chemins à utiliser : l'ancien atelier, avec une
        alerte au journal, s'il ne peut pas être déplacé (autre disque) ou si les deux ont un contenu."""
        old = self.root / "atelier"
        if not old.is_dir() or old == self.atelier:
            return self
        log = logging.getLogger("galadriel.instance")
        try:
            if self.atelier.is_dir() and any(self.atelier.iterdir()):
                log.error("atelier : %s et %s ont tous deux un contenu ; l'ancien reste utilisé", old, self.atelier)
                return replace(self, atelier=old)
            self.atelier.parent.mkdir(parents=True, exist_ok=True)
            if self.atelier.is_dir():
                self.atelier.rmdir()
            os.rename(old, self.atelier)
        except OSError as e:
            log.error("atelier : %s non déplacé vers %s (%s) ; l'ancien reste utilisé", old, self.atelier, e)
            return replace(self, atelier=old)
        log.info("atelier repris de %s dans %s", old, self.atelier)
        return self

    def migrate_inbox(self) -> int:
        """Reprend l'ancienne boîte d'arrivée `instances/<id>/inbox/` (avant homelab#471) dans la nouvelle, sans jamais
        écraser : un nom déjà pris reçoit un suffixe ` (n)`. Renvoie le nombre d'éléments déplacés ; rejouable."""
        old = self.root / "inbox"
        if not old.is_dir():
            return 0
        self.inbox.mkdir(parents=True, exist_ok=True)
        moved = 0
        for item in sorted(old.iterdir()):
            dest, n = self.inbox / item.name, 1
            while dest.exists() or dest.is_symlink():
                n += 1
                stem, suffix = (item.stem, item.suffix) if item.is_file() else (item.name, "")
                dest = self.inbox / f"{stem} ({n}){suffix}"
            os.rename(item, dest)
            moved += 1
        old.rmdir()
        return moved


def library_override(instance_id: str) -> Path | None:
    """Dossier de bibliothèque imposé à UNE instance par `GALADRIEL_LIBRARY_<ID>` (identifiant en majuscules, `-`
    devient `_`), à la place de `instances/<id>/library` (homelab#506 : réplique locale de GalWin, sans jonction).
    Par instance et jamais global : deux instances d'un même processus ne doivent pas partager une bibliothèque."""
    name = "GALADRIEL_LIBRARY_" + instance_id.upper().replace("-", "_")
    value = os.environ.get(name, "").strip()
    return Path(value).resolve() if value else None


def atelier_override(instance_id: str) -> Path | None:
    """Atelier imposé à UNE instance par `GALADRIEL_ATELIER_<ID>` (même forme que `GALADRIEL_LIBRARY_<ID>`), à la place
    de `inbox/<id>/.atelier` (homelab#507 : le dossier atelier que Syncthing partage avec le serveur, sur le PC)."""
    name = "GALADRIEL_ATELIER_" + instance_id.upper().replace("-", "_")
    value = os.environ.get(name, "").strip()
    return Path(value).resolve() if value else None


def inbox_override(instance_id: str) -> Path | None:
    """Boîte d'arrivée imposée à UNE instance par `GALADRIEL_INBOX_<ID>` (même forme que `GALADRIEL_LIBRARY_<ID>`), à la
    place de `<inbox>/<id>` : dossier de dépôt choisi à l'installation de GalWin. Sur un autre disque que l'atelier,
    l'ouverture d'un lot copie puis supprime (pas de lien dur)."""
    name = "GALADRIEL_INBOX_" + instance_id.upper().replace("-", "_")
    value = os.environ.get(name, "").strip()
    return Path(value).resolve() if value else None


def archive_override(instance_id: str) -> Path | None:
    """Archive imposée à UNE instance par `GALADRIEL_ARCHIVE_<ID>` (même forme que `GALADRIEL_LIBRARY_<ID>`), à la place
    de `<archives>/<id>` (ou `instances/<id>/archive`) : dossier choisi à l'installation de GalWin. Sur un autre disque
    que l'atelier, l'archivage copie puis supprime (pas de lien dur)."""
    name = "GALADRIEL_ARCHIVE_" + instance_id.upper().replace("-", "_")
    value = os.environ.get(name, "").strip()
    return Path(value).resolve() if value else None


class Instance:
    """Une photothèque et tout ce qui travaille dessus. Les routes de l'API reçoivent ses éléments, jamais des chemins
    globaux."""

    def __init__(
        self,
        paths: InstancePaths,
        db: Database,
        *,
        id: str,
        trash_days: float | None = None,
        scan_slots: ScanSlots | None = None,
        models: Path | None = None,
    ):
        self.id = id
        self.paths = paths
        self.db = db
        # Gelée pour sa sauvegarde (homelab#462, `backup.FreezeWatcher`) : les écritures sont refusées.
        self.frozen = False
        # Une écriture à la fois dans CETTE bibliothèque : scan, métadonnées, opérations, exécution du plan.
        self.write_lock: threading.Lock = write_lock(paths.library)
        # Corbeille : sans délai (GalWin), le propriétaire la vide lui-même et le scan y inscrit ce qui a disparu ; sur
        # le serveur, ce qui disparaît a été supprimé par une publication.
        self.trash = Trash(db, paths.library, paths.thumbs, paths.trash)
        self.keeps_missing = trash_days is None
        self.scan_job = ScanJob(self.scanner, self.write_lock, scan_slots, name=id, report=paths.scan_report)
        # Opérations sur les fichiers (homelab#421-423).
        self.ops = LibraryOps(
            db,
            paths.library,
            paths.thumbs,
            paths.library_previews,
            self.trash,
            trash_days=trash_days,
            reindex=lambda rels: self.scanner().index_files(rels),
        )
        self.atelier = Atelier(paths.atelier)
        self.previews = Previews(paths.atelier_previews)
        self.plan_run = PlanRun(self.atelier, db, paths.library, paths.archive, paths.thumbs, self.previews)
        self.recent_places = RecentPlaces(paths.recent_places)  # lieux choisis, proposés en premier ensuite
        self.inbox = Inbox(paths.inbox, self.atelier, shots=self.plan_run.shots)  # dates lues une fois (homelab#480)
        # Personnes sur les photos (moteur local de GalWin) : rien n'est lu ni créé avant la première demande.
        self.people = People(
            db,
            paths.library,
            paths.people,
            paths.people_backup,
            models or paths.state / "models",
            journal=self.ops.journal,
            atelier=self.atelier,
            previews=self.previews,
        )
        # Doublons (moteur local de GalWin) : le premier scan calcule les empreintes, rien avant lui.
        self.duplicates = Duplicates(
            db, paths.library, paths.duplicates, models or paths.state / "models", self.atelier, self.previews
        )
        self.transfer = Transfer(self.inbox)  # vers l'atelier du PC GalWin, s'il y en a un (homelab#507)

    def scanner(self, *, make_thumbs: bool = True) -> Scanner:
        trash = self.trash if self.keeps_missing else None
        return Scanner(self.db, self.paths.library, self.paths.thumbs, make_thumbs=make_thumbs, trash=trash)

    def close(self) -> None:
        """À l'arrêt : tâches de fond terminées, puis base fermée."""
        self.people.close()
        self.duplicates.close()
        self.db.dispose()

    def recover(self) -> None:
        """Au démarrage : une opération interrompue par un arrêt est défaite, la corbeille expirée est vidée."""
        if self.paths.library.is_dir():
            self.ops.recover()
            self.ops.maybe_purge()

    @classmethod
    def open(
        cls,
        roots: Roots,
        instance_id: str,
        *,
        trash_days: float | None = None,
        scan_slots: ScanSlots | None = None,
        models: Path | None = None,
    ) -> Instance:
        """Ouvre une instance du registre : sa base est créée ou migrée au passage, sous un verrou de fichier (la
        console, Galadriel et une commande peuvent l'ouvrir en même temps)."""
        paths = InstancePaths.under(roots, instance_id)
        if moved := paths.migrate_inbox():
            logging.getLogger("galadriel.instance").info(
                "instance %s : %d élément(s) repris de l'ancienne boîte d'arrivée", instance_id, moved
            )
        paths = paths.migrate_atelier()
        paths.create()
        db = Database(sqlite_url(paths.database), "instance")
        db.upgrade(lock=paths.state / "galadriel.lock")
        return cls(paths, db, id=instance_id, trash_days=trash_days, scan_slots=scan_slots, models=models)

    def forget_user(self, user_id: int) -> None:
        """Un compte de la base commune a été supprimé : ce qui le désigne ici disparaît (pas de clé étrangère entre
        les deux bases)."""
        from .db.models import ShareUser

        with self.db.session() as s:
            s.query(ShareUser).filter(ShareUser.user_id == user_id).delete()
