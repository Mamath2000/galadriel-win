"""Registre des instances, dans la base commune (homelab#457).

Seule la console crée une instance (son écran « Instances », ou en secours `python -m app.console create-instance`) :
il n'y a pas d'instance par défaut. Galadriel lit le registre pour savoir quelles instances il sert.
"""

from __future__ import annotations

from sqlalchemy import select

from .config import Roots, Settings
from .db import Database
from .db.core import INSTANCE_ID, InstanceRecord
from .instance import Instance, InstancePaths, archive_override, inbox_override


class RegistryError(Exception):
    """Refus lisible (identifiant invalide, déjà pris, instance inconnue) ; `status` est le code HTTP de la console."""

    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


class Registry:
    def __init__(self, core: Database, roots: Roots):
        self.core = core
        self.roots = roots

    def list(self) -> list[InstanceRecord]:
        with self.core.session() as s:
            return list(s.scalars(select(InstanceRecord).order_by(InstanceRecord.id)))

    def get(self, instance_id: str) -> InstanceRecord | None:
        with self.core.session() as s:
            return s.get(InstanceRecord, instance_id)

    def require(self, instance_id: str) -> InstanceRecord:
        """L'instance du registre ; sinon une erreur qui dit lesquelles existent."""
        found = self.get(instance_id)
        if found is None:
            known = ", ".join(i.id for i in self.list()) or "aucune"
            raise RegistryError(f"instance inconnue : {instance_id!r} (instances du registre : {known})")
        return found

    def paths(self, instance_id: str) -> InstancePaths:
        return InstancePaths.under(self.roots, instance_id)

    def create(self, instance_id: str, name: str | None = None) -> InstanceRecord:
        """Inscrit une instance et crée son arborescence et sa base. L'identifiant est figé : c'est le nom de son
        dossier. Un dossier déjà présent sous ce nom est refusé, pour ne jamais adopter des fichiers inconnus ; une
        boîte d'arrivée ou une archive désignée par son chemin (`GALADRIEL_INBOX_<ID>`, `GALADRIEL_ARCHIVE_<ID>` :
        choisie à l'installation de GalWin) est voulue, et peut déjà contenir des photos."""
        if not INSTANCE_ID.match(instance_id or ""):
            raise RegistryError("identifiant invalide : 2 à 32 caractères, minuscules, chiffres et tirets", 422)
        if self.get(instance_id) is not None:
            raise RegistryError(f"l'instance {instance_id!r} existe déjà")
        paths = self.paths(instance_id)
        for folder, chosen in (
            (paths.root, None),
            (paths.inbox, inbox_override(instance_id)),
            (paths.archive, archive_override(instance_id)),
        ):
            if chosen is None and folder.exists() and any(folder.iterdir()):
                raise RegistryError(f"le dossier {folder} existe déjà et n'est pas vide")
        record = InstanceRecord(id=instance_id, name=(name or "").strip() or instance_id)
        with self.core.session() as s:
            s.add(record)
        inst = Instance.open(self.roots, instance_id)
        inst.db.dispose()
        return record

    def is_open(self, instance_id: str) -> bool:
        """Au registre et pas désactivée : servie."""
        record = self.get(instance_id)
        return record is not None and record.disabled_at is None

    def rename(self, instance_id: str, name: str) -> InstanceRecord:
        """Change le nom affiché ; l'identifiant, lui, est figé."""
        if not name.strip():
            raise RegistryError("le nom de l'instance ne peut pas être vide", 422)
        with self.core.session() as s:
            record = s.get(InstanceRecord, instance_id)
            if record is None:
                raise RegistryError(f"instance inconnue : {instance_id!r}", 404)
            record.name = name.strip()
            return record


def open_core(settings: Settings) -> Database:
    """La base commune, migrée au passage. La console et Galadriel l'ouvrent tous les deux et peuvent démarrer en même
    temps : un verrou de fichier empêche de jouer deux fois la même migration."""
    core = Database(settings.core_url, "core")
    core.upgrade(lock=settings.core_db.parent / "core.lock")
    return core


def open_instance(settings: Settings, instance_id: str) -> Instance:
    """Une instance du registre pour une commande (`--instance`) ; `RegistryError` si elle est inconnue."""
    core = open_core(settings)
    try:
        Registry(core, settings.roots).require(instance_id)
    finally:
        core.dispose()
    return Instance.open(settings.roots, instance_id, trash_days=settings.trash_expiry)
