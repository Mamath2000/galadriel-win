"""Ce que la console fait des instances : les créer avec leur propriétaire, les renommer, corriger le nom et
l'adresse des propriétaires, les désactiver, les supprimer, voir leur occupation. Une suppression met les fichiers de
côté (`.deleted/` de chaque racine), elle n'efface rien.

Des tailles et des nombres, jamais les photos : ni nom de fichier, ni dossier, ni image ne sortent d'ici. Chaque action
est inscrite au journal de la console (`console_event`).
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.exc import SQLAlchemyError

from ..auth.service import AuthError, AuthService, clean_email
from ..auth.sessions import utcnow
from ..auth.twofactor import clear as clear_two_factor
from ..backup import Freeze
from ..config import Settings
from ..db import Database, sqlite_url
from ..db.core import AuthSession, ConsoleEvent, InstanceRecord, SyncInstance, SyncStation, User, UserProfile
from ..db.models import Photo, ShareUser
from ..images import is_supported
from ..instance import InstancePaths
from ..mail.queue import mail_enabled
from ..mail.sender import Mailer
from ..registry import Registry, RegistryError
from ..sync.requests import request_reconcile
from ..usage import Usage
from ..video import is_video

log = logging.getLogger("galadriel.console")

# Instances supprimées, dans chaque racine : ce sont des volumes différents, entre lesquels rien ne se renomme. Le point
# initial ne peut pas être celui d'un identifiant d'instance.
DELETED = ".deleted"


def image_count(roots: list[Path]) -> int:
    """Photos et vidéos présentes, indexés ou non (boîte d'arrivée, atelier, archive, corbeille)."""
    return sum(is_supported(Path(f)) or is_video(f) for root in roots for _, _, files in os.walk(root) for f in files)


def photo_count(paths: InstancePaths) -> int | None:
    """Photos indexées d'une instance ; None si sa base est absente ou illisible (jamais créée ni migrée d'ici)."""
    if not paths.database.is_file():
        return None
    db = Database(sqlite_url(paths.database), "instance")
    try:
        with db.session() as s:
            return s.scalar(select(func.count()).select_from(Photo)) or 0
    except SQLAlchemyError:
        log.warning("base illisible : %s", paths.database, exc_info=True)
        return None
    finally:
        db.dispose()


class Hosting:
    def __init__(self, core: Database, settings: Settings, mailer: Mailer | None = None):
        self.core = core
        self.mailer = mailer  # réveillé après un dépôt ; None en ligne de commande, la console web enverra
        self.roots = settings.roots
        self.registry = Registry(core, self.roots)
        self.usage = Usage(lambda i: [root / i for root in self.roots.all()])

    def record(self, by: str | None, kind: str, instance_id: str | None, summary: str) -> None:
        """Inscrit une action au journal ; `by` vide = ligne de commande."""
        with self.core.session() as s:
            s.add(ConsoleEvent(at=utcnow(), manager=by, kind=kind, instance_id=instance_id, summary=summary[:500]))

    def journal(self, limit: int = 200) -> list[ConsoleEvent]:
        with self.core.session() as s:
            return list(s.scalars(select(ConsoleEvent).order_by(ConsoleEvent.id.desc()).limit(limit)))

    def create_instance(
        self,
        instance_id: str,
        name: str | None,
        *,
        owner: str,
        owner_name: str | None = None,
        email: str | None = None,
        by: str | None = None,
        invite: bool = False,
    ) -> tuple[InstanceRecord, User, str | None]:
        """Crée une instance et son propriétaire ; renvoie aussi son mot de passe temporaire, montré une seule fois, ou
        None s'il est invité par e-mail (`AuthService.create_user`)."""
        auth = AuthService(self.core, instance_id)
        # Compte vérifié avant de créer quoi que ce soit : pas d'instance sans propriétaire.
        username, address = auth._clean_username(owner), auth._clean_email(email)
        with self.core.session() as s:
            if s.scalar(select(User.id).where(User.username == username)) is not None:
                raise AuthError("username_taken", 409)
            if address and s.scalar(select(User.id).where(User.email == address)) is not None:
                raise AuthError("email_taken", 409)
        record = self.registry.create(instance_id, name)
        user, password = auth.create_user(username, owner_name, UserProfile.OWNER.value, address, invite=invite)
        how = " invité par e-mail" if password is None else ""
        self.record(
            by, "instance_created", record.id, f"Instance « {record.name} » créée, propriétaire {username}{how}"
        )
        self._wake()
        return record, user, password

    def rename(self, instance_id: str, name: str, *, by: str | None = None) -> InstanceRecord:
        before = self.registry.get(instance_id)
        record = self.registry.rename(instance_id, name)
        if before is not None and before.name != record.name:
            self.record(by, "instance_renamed", record.id, f"« {before.name} » renommée « {record.name} »")
        return record

    def _wake(self) -> None:
        if self.mailer is not None:
            self.mailer.wake()

    def _owner(self, instance_id: str, user_id: int) -> User:
        """Un propriétaire de l'instance. Les autres comptes sont l'affaire du propriétaire."""
        user = AuthService(self.core, instance_id).get_user(user_id)
        if user.profile is not UserProfile.OWNER:
            raise AuthError("user_not_found", 404)
        return user

    def _record_of(self, instance_id: str) -> InstanceRecord:
        record = self.registry.get(instance_id)
        if record is None:
            raise RegistryError(f"instance inconnue : {instance_id!r}", 404)
        return record

    def update_owner(
        self, instance_id: str, user_id: int, *, name: str | None, email: str | None, by: str | None = None
    ) -> tuple[User, bool]:
        """Nom et adresse d'un propriétaire, jamais son identifiant. Renvoie aussi vrai si une nouvelle invitation est
        partie : changer l'adresse d'un compte pas encore activé annule la précédente."""
        before = self._owner(instance_id, user_id)
        address = before.email if email is None else clean_email(email)
        if before.password_hash is None and not address:
            raise AuthError("email_required", 409)  # sans adresse, ce compte ne pourrait plus jamais s'ouvrir
        auth = AuthService(self.core, instance_id)
        try:
            user = auth.update_user(user_id, name=name, email=email, acting=before)
        except AuthError as e:
            # « à quelqu'un d'une autre instance, faites un partage » ne concerne pas le gestionnaire
            raise (AuthError("email_taken", 409) if e.code == "email_elsewhere" else e) from None
        changed = [w for w, x in (("nom", user.name != before.name), ("adresse", user.email != before.email)) if x]
        if changed:
            summary = f"{' et '.join(changed).capitalize()} du compte {user.username} modifié"
            self.record(by, "owner_updated", instance_id, summary)
        invited = False
        if user.password_hash is None and user.email != before.email:
            if self._record_of(instance_id).disabled_at is None and mail_enabled(self.core):
                self.send_owner_link(instance_id, user_id, by=by)
                invited = True
        return user, invited

    def send_owner_link(self, instance_id: str, user_id: int, *, by: str | None = None) -> User:
        """Envoie à un propriétaire un lien pour choisir son mot de passe, ou une nouvelle invitation."""
        user = AuthService(self.core, instance_id).send_link(self._owner(instance_id, user_id).id)
        what = "Lien de mot de passe envoyé" if user.password_hash else "Nouvelle invitation envoyée"
        self.record(by, "link_sent", instance_id, f"{what} à {user.username}")
        self._wake()
        return user

    def set_disabled(self, instance_id: str, disabled: bool, *, by: str | None = None) -> None:
        """Désactive (sessions fermées, plus de connexion, partages ni synchro) ou réactive. Les fichiers restent."""
        with self.core.session() as s:
            record = s.get(InstanceRecord, instance_id)
            if record is None:
                raise RegistryError(f"instance inconnue : {instance_id!r}", 404)
            if (record.disabled_at is not None) == disabled:
                return
            record.disabled_at = utcnow() if disabled else None
            if disabled:
                users = select(User.id).where(User.instance_id == instance_id)
                s.execute(delete(AuthSession).where(AuthSession.user_id.in_(users)))
            name = record.name
            what = "désactivée" if disabled else "réactivée"
            request_reconcile(s, instance_id, f"instance {what}")
        kind = "instance_disabled" if disabled else "instance_enabled"
        self.record(by, kind, instance_id, f"Instance « {name} » {what}")

    def content(self, instance_id: str) -> dict:
        """Ce qu'une suppression mettrait de côté : des nombres seulement."""
        self._record_of(instance_id)
        paths = self.registry.paths(instance_id)
        roots = [paths.library, paths.inbox, paths.archive]
        if not paths.atelier.is_relative_to(paths.inbox):  # l'atelier est d'ordinaire dans la boîte d'arrivée (#507)
            roots.append(paths.atelier)
        return {"files": image_count(roots)}

    def delete_instance(self, instance_id: str, confirm: str, *, by: str | None = None) -> str:
        """Retire une instance désactivée et ses comptes du registre. Ses dossiers sont déplacés, jamais effacés, dans
        `.deleted/<nom renvoyé>` de chaque racine. Avec des photos, `confirm` doit reprendre l'identifiant."""
        record = self._record_of(instance_id)
        if record.disabled_at is None:
            raise AuthError("instance_not_disabled", 409)
        paths = self.registry.paths(instance_id)
        if Freeze(paths).requested():
            raise AuthError("backup_in_progress", 409)
        files = self.content(instance_id)["files"]
        if files and confirm != instance_id:
            raise AuthError("confirmation_required", 409)

        aside = f"{instance_id}-{utcnow():%Y%m%d-%H%M%S}"
        moved: list[tuple[Path, Path]] = []
        try:
            for root in self.roots.all():
                source, target = root / instance_id, root / DELETED / aside
                if source.is_dir():
                    target.parent.mkdir(exist_ok=True)
                    os.rename(source, target)
                    moved.append((source, target))
            with self.core.session() as s:
                users = list(s.scalars(select(User.id).where(User.instance_id == instance_id)))
                s.execute(delete(SyncInstance).where(SyncInstance.instance_id == instance_id))
                s.execute(delete(SyncStation).where(SyncStation.instance_id == instance_id))
                s.execute(delete(User).where(User.instance_id == instance_id))
                s.execute(delete(InstanceRecord).where(InstanceRecord.id == instance_id))
                request_reconcile(s, instance_id, "instance supprimée")
        except BaseException:
            for source, target in reversed(moved):
                os.rename(target, source)
            raise
        self.usage.forget(instance_id)
        self._forget_users(users)
        self.record(
            by,
            "instance_deleted",
            instance_id,
            f"Instance « {record.name} » supprimée ({files} fichier(s) d'images mis de côté dans {DELETED}/{aside})",
        )
        return aside

    def _forget_users(self, users: list[int]) -> None:
        """Les comptes supprimés disparaissent des partages des autres instances."""
        for other in self.registry.list():
            database = self.registry.paths(other.id).database
            if not users or not database.is_file():
                continue
            db = Database(sqlite_url(database), "instance")
            try:
                with db.session() as s:
                    s.execute(delete(ShareUser).where(ShareUser.user_id.in_(users)))
            except SQLAlchemyError:  # sans gravité : un numéro de compte n'est jamais réattribué
                log.warning("partages non nettoyés : %s", database, exc_info=True)
            finally:
                db.dispose()

    def reset_account(self, user: User, *, by: str | None = None) -> str:
        password = AuthService(self.core, user.instance_id).reset_password(user.id)
        self.record(by, "password_reset", user.instance_id, f"Mot de passe de {user.username} réinitialisé")
        return password

    def reset_two_factor(self, user: User, *, by: str | None = None) -> User:
        """Retire la double authentification d'un compte (téléphone perdu) et ferme ses sessions ;
        son mot de passe reste le même. N'a pas besoin de la clé `GALADRIEL_TOTP_KEY`."""
        with self.core.session() as s:
            row = s.get(User, user.id)
            if row is None:
                raise AuthError("user_not_found", 404)
            clear_two_factor(s, row)
        summary = f"Double authentification de {row.username} réinitialisée"
        self.record(by, "two_factor_reset", row.instance_id, summary)
        self._wake()
        return row

    def reset_owner_two_factor(self, instance_id: str, user_id: int, *, by: str | None = None) -> User:
        return self.reset_two_factor(self._owner(instance_id, user_id), by=by)

    def _disks(self) -> list[dict]:
        """Place des disques qui portent les instances, la boîte d'arrivée et les archives ; un disque commun n'est
        donné qu'une fois, le premier étant celui des instances."""
        labels = {"instances": self.roots.instances, "inbox": self.roots.inbox, "archives": self.roots.archives}
        disks: dict[int, dict] = {}
        for label, root in labels.items():
            if root is None:
                continue
            device = root.stat().st_dev
            if device not in disks:
                usage = shutil.disk_usage(root)
                disks[device] = {"holds": [], "total": usage.total, "free": usage.free}
            disks[device]["holds"].append(label)
        return list(disks.values())

    def overview(self) -> dict:
        """Les instances, leurs propriétaires et leur occupation, et l'espace du disque qui les porte."""
        records = self.registry.list()
        with self.core.session() as s:
            accounts = dict(s.execute(select(User.instance_id, func.count()).group_by(User.instance_id)).all())
            owners: dict[str, list[User]] = {}
            for u in s.scalars(select(User).where(User.profile == UserProfile.OWNER).order_by(User.id)):
                owners.setdefault(u.instance_id, []).append(u)
        measures = self.usage.get([r.id for r in records])
        return {
            "instances": [
                {
                    "id": r.id,
                    "name": r.name,
                    "created_at": r.created_at,
                    "disabled": r.disabled_at is not None,
                    "owners": [owner_dto(u) for u in owners.get(r.id, [])],
                    "accounts": accounts.get(r.id, 0),
                    "photos": photo_count(self.registry.paths(r.id)),
                    "size": measures[r.id].size if r.id in measures else None,
                    "measured_at": measures[r.id].at if r.id in measures else None,
                }
                for r in records
            ],
            "disks": self._disks(),
            # une mesure finie depuis la lecture ci-dessus compte aussi : l'interface doit revenir la chercher
            "measuring": self.usage.running or len(measures) < len(records),
        }


def owner_dto(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "name": user.name,
        "email": user.email,
        "must_change_password": bool(user.must_change_password),
        "activated": user.password_hash is not None,  # faux : invité, n'a pas encore choisi son mot de passe
        "last_login_at": user.last_login_at,
        "two_factor": user.totp_enabled_at is not None,
    }
