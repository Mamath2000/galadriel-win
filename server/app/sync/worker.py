"""Côté console : fait converger Syncthing vers l'état voulu des instances (homelab#471).

La console ne rejoue pas les demandes une à une : pour une instance qui en a, elle relit **tout** son état voulu,
le compare à la configuration de Syncthing et corrige l'écart. Une demande rejouée, un arrêt au milieu, une
configuration de Syncthing perdue ou modifiée à la main : le passage suivant remet tout d'équerre. Un passage complet
a lieu au démarrage et toutes les heures.

**Rien de la base n'est cru sur parole** (Galadriel, exposé, peut y écrire) : l'instance doit être au registre, le
chemin est calculé ici (`<inbox>/<instance>/<dirname>`, `dirname` revalidé), l'ID d'appareil revalidé, le compte
doit être propriétaire ou opérateur de cette instance, et les plafonds sont réappliqués.

Deux choses viennent du téléphone (`discover`, à chaque tour) : un appareil inconnu dont l'identifiant commence par le
code donné par un utilisateur est associé à son compte ; un dossier qu'un téléphone associé partage avec le serveur est
accepté, en Réception seule, dans la boîte d'arrivée de son instance. Nom et identifiant de ce dossier ne sont pas crus
non plus : le nom est nettoyé, un identifiant déjà pris par un autre dossier du serveur est refusé.

Le PC GalWin de l'instance (`SyncStation`, homelab#507) reçoit le **dossier atelier** (`<inbox>/<instance>/.atelier`),
en envoi-réception, avec un versionnage « corbeille » de 30 jours côté serveur : c'est là que l'export du PC supprime
les originaux partis à l'archive. Il ne reçoit aucun dossier de téléphone.

Périmètre dans Syncthing : les dossiers rangés dans `<inbox>/<instance>/` dont le nom commence par « Galadriel · », et
les appareils nommés `galadriel.<instance>: …`. La console ne touche à rien d'autre.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

from sqlalchemy import func, select, update

from ..config import Roots
from ..db import Database
from ..db.core import (
    INSTANCE_ID,
    InstanceRecord,
    SyncDevice,
    SyncFolder,
    SyncInstance,
    SyncPairing,
    SyncRequest,
    SyncRequestStatus,
    SyncState,
    SyncStation,
    User,
    UserProfile,
)
from ..instance import ATELIER_DIR
from ..mail.queue import enqueue
from ..mail.templates import SYNC_DEVICE, one_line
from .device_id import canonical
from .requests import (
    DEVICE,
    FOLDER,
    MAX_DEVICES,
    MAX_FOLDERS,
    atelier_folder_id,
    clean_label,
    library_folder_id,
    request_reconcile,
    utcnow,
)
from .syncthing import Client, KeyRefused, Rejected, SyncthingSettings, Unavailable

log = logging.getLogger("galadriel.sync")

POLL = 10.0  # secondes entre deux lectures des demandes
FULL = timedelta(hours=1)  # passage complet
RETRY = [timedelta(minutes=m) for m in (1, 5, 15, 30, 60)]
MOUNT_MARK = ".galadriel-mount"  # dossier témoin : Syncthing voit-il bien GALADRIEL_INBOX ?
LABEL = "Galadriel · "  # début du nom, dans Syncthing, d'un dossier géré ici
TRASH_DAYS = 30  # versionnage du dossier atelier côté serveur : ce que le PC supprime y reste ce nombre de jours
# Motifs ignorés du dossier atelier, des deux côtés (`.stignore` n'est pas synchronisé) : temporaires des écritures
# atomiques du moteur (`.plan.json.<hasard>.tmp`, `write_json_atomic`) et fichiers que Windows ou macOS déposent.
ATELIER_IGNORES = ["(?d).*.tmp", "(?d)Thumbs.db", "(?d)desktop.ini", "(?d).DS_Store"]
# Bibliothèque publiée par GalWin (homelab#508), mêmes motifs des deux côtés : la corbeille et le journal du moteur
# (`.galadriel/`, à la racine) restent sur le PC, comme ses temporaires (`.galadriel-*`, écritures d'exiftool) ;
# `.galadriel.json` (identité des dossiers et favoris, homelab#509) est publié.
LIBRARY_IGNORES = [
    "/.galadriel",
    "(?d).galadriel-*",
    "(?d).*.tmp",
    "(?d)*_exiftool_tmp",
    "(?d)Thumbs.db",
    "(?d)desktop.ini",
    "(?d).DS_Store",
]
# Pourquoi Syncthing n'écrit pas dans la bibliothèque : ses messages portent des chemins, seul ce code est gardé.
CAUSES = (
    ("denied", ("permission denied", "operation not permitted")),
    ("full", ("no space left", "insufficient space", "disk quota exceeded")),
    ("read_only", ("read-only file system",)),
)
_FOLDER = re.compile(r"^galadriel\.([a-z0-9-]{2,32})\.(\d+)$")  # identifiant des dossiers créés avant l'association
_REMOTE_ID = re.compile(r"^[^/\\\x00-\x1f\x7f]{1,128}$")
_DIRNAME_BAD = re.compile(r"[\\/\x00-\x1f]")


def device_name(instance_id: str, name: str) -> str:
    return f"galadriel.{instance_id}: {name}"


def safe_dirname(value: str) -> bool:
    return bool(value) and value == value.strip() and not value.startswith(".") and not _DIRNAME_BAD.search(value)


@dataclass
class Wanted:
    """État voulu d'une instance, tel que la console l'accepte."""

    folders: dict[str, dict] = field(default_factory=dict)  # ID de dossier -> objet de config Syncthing
    devices: dict[str, str] = field(default_factory=dict)  # ID d'appareil -> nom
    dirs: list[str] = field(default_factory=list)  # dossiers de la boîte d'arrivée à créer
    added_by: dict[str, int] = field(default_factory=dict)  # ID d'appareil -> compte qui l'a déclaré
    refused: list[str] = field(default_factory=list)
    station: str | None = None  # ID d'appareil du PC GalWin : pas un téléphone (son e-mail part de l'appairage)
    atelier: bool = False  # le dossier atelier est voulu (il y a un PC)
    library: bool = False  # la bibliothèque est reçue du PC (homelab#508)


class Reconciler:
    def __init__(
        self,
        core: Database,
        roots: Roots,
        settings: SyncthingSettings,
        *,
        client: Client | None = None,
        now: Callable = utcnow,
    ):
        self.core, self.roots, self.settings = core, roots, settings
        self.client = client or Client(settings)
        self.now = now
        self.server_id: str | None = None
        self.last_error: str | None = None
        self.paused_until = None
        self._failures = 0
        self._last_full = None
        self._lock = threading.RLock()  # un passage à la fois
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None

    def configure(self, settings: SyncthingSettings) -> None:
        """Adresse et clé saisies dans la console : prises en compte tout de suite, par un passage complet."""
        with self._lock:  # jamais au milieu d'un passage
            self.settings = self.client.settings = settings
            self.server_id = self.last_error = self.paused_until = self._last_full = None
            self._failures = 0
            if not settings.configured:
                self._publish(configured=False, error=None)
        self.wake()

    @property
    def inbox_host(self) -> Path:
        return self.roots.inbox

    # --- état du serveur ----------------------------------------------------------------------------------------
    def check(self) -> dict:
        """Joint Syncthing : clé, ID du serveur, version, montage de la boîte d'arrivée ; publie le résultat dans
        `sync_state`. Lève `Unavailable` ou `KeyRefused`."""
        if not self.settings.configured:
            self._publish(configured=False, error=None)
            raise Unavailable("adresse ou clé de l'API de Syncthing absente (écran Syncthing de la console)")
        try:
            status = self.client.get("/rest/system/status")
            version = (self.client.get("/rest/system/version") or {}).get("version")
            self.server_id = canonical(status["myID"])
            self._check_mount()
            # pas d'ouverture de port par UPnP / NAT-PMP sur le routeur : la synchro passe par les relais ou le VPN
            self.client.patch("/rest/config/options", {"natEnabled": False})
        except (Unavailable, KeyRefused, Rejected) as e:
            self._publish(configured=True, error=str(e)[:300])
            raise
        except (KeyError, TypeError, ValueError) as e:
            self._publish(configured=True, error=f"réponse inattendue de Syncthing : {e}"[:300])
            raise Unavailable(str(e)) from None
        self._publish(configured=True, error=None, server=self.server_id, version=version)
        return {"server_device_id": self.server_id, "version": version}

    def _check_mount(self) -> None:
        mark = self.inbox_host / MOUNT_MARK
        mark.mkdir(parents=True, exist_ok=True)
        seen = self.client.get("/rest/system/browse", current=f"{self.settings.inbox}/{MOUNT_MARK}") or []
        if not any(str(p).rstrip("/").endswith(MOUNT_MARK) for p in seen):
            raise Rejected(
                f"Syncthing ne voit pas {self.settings.inbox}/{MOUNT_MARK} : le volume de la boîte d'arrivée "
                "manque au service syncthing (compose)"
            )

    def _library_seen(self, instance_id: str) -> bool:
        """Syncthing voit-il la bibliothèque de l'instance (volume `GALADRIEL_INSTANCES`, homelab#508) ?"""
        self.library_host(instance_id).mkdir(parents=True, exist_ok=True)
        where = f"{self.settings.instances}/{instance_id}/library"
        seen = self.client.get("/rest/system/browse", current=where) or []
        return any(str(p).rstrip("/").endswith(f"/{instance_id}/library") for p in seen)

    def _publish(self, *, configured: bool, error: str | None, server: str | None = None, version=None) -> None:
        with self.core.session() as s:
            row = s.get(SyncState, 1) or SyncState(id=1)
            row.configured, row.error, row.checked_at = configured, error, self.now()
            if server:
                row.server_device_id, row.version = server, version
            s.merge(row)

    # --- état voulu ---------------------------------------------------------------------------------------------
    def wanted(self, instance_id: str) -> Wanted:
        w = Wanted()
        with self.core.session() as s:
            row = s.get(SyncInstance, instance_id)
            record = s.get(InstanceRecord, instance_id) if INSTANCE_ID.match(instance_id) else None
            known = record is not None and record.disabled_at is None
            if not (row and row.enabled and known):
                return w
            # les téléphones d'abord, avec ou sans partage : c'est une fois déclaré qu'un téléphone peut en proposer
            devices = (
                select(SyncDevice, User)
                .join(User, User.id == SyncDevice.user_id)
                .where(SyncDevice.instance_id == instance_id)
                .order_by(SyncDevice.added_at)
            )
            for device, user in s.execute(devices).all():
                short = device.device_id[:7]
                if not _may_import(user, instance_id):
                    w.refused.append(f"{short} : compte d'une autre instance, ou sans droit d'import")
                    continue
                try:
                    phone = canonical(device.device_id)
                except ValueError:
                    w.refused.append(f"{short} : ID d'appareil invalide")
                    continue
                if phone == self.server_id:
                    w.refused.append(f"{short} : ID du serveur lui-même")
                    continue
                if len(w.devices) >= MAX_DEVICES:
                    w.refused.append(f"{short} : plus de {MAX_DEVICES} téléphones")
                    continue
                w.devices[phone] = device_name(instance_id, device.name)
                w.added_by[phone] = user.id
            folders = (
                select(SyncFolder)
                .where(SyncFolder.instance_id == instance_id, SyncFolder.removed_at.is_(None))
                .order_by(SyncFolder.id)
            )
            per_device: dict[str, int] = {}
            for folder in s.scalars(folders):
                fid, phone = folder.remote_id, folder.device_id
                if phone not in w.devices:
                    continue  # téléphone refusé ci-dessus
                if w.added_by[phone] != folder.user_id or not _REMOTE_ID.match(fid):
                    w.refused.append(f"partage n° {folder.id} : compte ou identifiant refusé")
                    continue
                path = PurePosixPath(self.settings.inbox) / instance_id / folder.dirname
                if not safe_dirname(folder.dirname) or path.parent != PurePosixPath(self.settings.inbox) / instance_id:
                    w.refused.append(f"{fid} : nom de dossier refusé")
                    continue
                if per_device.get(phone, 0) >= MAX_FOLDERS:
                    w.refused.append(f"{fid} : plus de {MAX_FOLDERS} partages pour ce téléphone")
                    continue
                per_device[phone] = per_device.get(phone, 0) + 1
                w.dirs.append(folder.dirname)
                w.folders[fid] = {
                    "id": fid,
                    "label": f"{LABEL}{instance_id} · {folder.dirname}",
                    "path": str(path),
                    "type": "receiveonly",
                    "devices": [{"deviceID": phone}],  # le serveur s'y ajoute de lui-même
                    "fsWatcherEnabled": True,
                    "rescanIntervalS": 3600,
                    "ignorePerms": True,
                    "paused": False,
                }
            self._add_station(s, instance_id, w)
        return w

    def _add_station(self, s, instance_id: str, w: Wanted) -> None:
        """Le PC GalWin (homelab#507) : déclaré, et seul appareil du dossier atelier de l'instance, en envoi-réception
        avec versionnage. Il ne reçoit aucun dossier de téléphone."""
        station = s.get(SyncStation, instance_id)
        if station is None:
            return
        user = s.get(User, station.user_id)
        if user is None or user.instance_id != instance_id or user.profile is not UserProfile.OWNER:
            w.refused.append("poste GalWin : déclaré par un compte qui n'est pas propriétaire de l'instance")
            return
        try:
            pc = canonical(station.device_id)
        except ValueError:
            w.refused.append("poste GalWin : ID d'appareil invalide")
            return
        if pc == self.server_id or pc in w.devices or s.get(SyncDevice, pc) is not None:
            w.refused.append("poste GalWin : ID d'appareil déjà pris")
            return
        fid = atelier_folder_id(instance_id)
        if (
            fid in w.folders
        ):  # un téléphone ne peut pas prendre cet identifiant (`_accept`), mais la base ne fait pas foi
            w.refused.append(f"{fid} : identifiant déjà pris par un partage de téléphone")
            return
        w.station, w.atelier = pc, True
        w.devices[pc] = device_name(instance_id, station.name)
        w.folders[fid] = {
            "id": fid,
            "label": f"{LABEL}{instance_id} · atelier",
            "path": str(PurePosixPath(self.settings.inbox) / instance_id / ATELIER_DIR),
            "type": "sendreceive",
            "devices": [{"deviceID": pc}],
            "fsWatcherEnabled": True,
            "rescanIntervalS": 3600,
            "ignorePerms": True,
            "paused": False,
            "versioning": {"type": "trashcan", "params": {"cleanoutDays": str(TRASH_DAYS)}},
        }
        # la bibliothèque, publiée par le PC (homelab#508) : réception seule ici, versionnage pour ne rien perdre d'une
        # suppression faite par erreur sur le PC ; le PC la tient en pause hors publication
        lid = library_folder_id(instance_id)
        if lid in w.folders:
            w.refused.append(f"{lid} : identifiant déjà pris par un partage de téléphone")
            return
        w.library = True
        w.folders[lid] = {
            "id": lid,
            "label": f"{LABEL}{instance_id} · bibliothèque",
            "path": str(PurePosixPath(self.settings.instances) / instance_id / "library"),
            "type": "receiveonly",
            "devices": [{"deviceID": pc}],
            "fsWatcherEnabled": False,  # rien ne change ici hors des publications
            "rescanIntervalS": 3600,
            "ignorePerms": True,
            "paused": False,
            "versioning": {"type": "trashcan", "params": {"cleanoutDays": str(TRASH_DAYS)}},
        }

    def library_host(self, instance_id: str) -> Path:
        return self.roots.instances / instance_id / "library"

    def refresh_stations(self) -> None:
        """Relève pour chaque PC déclaré s'il est connecté, quand il a été vu, et s'il l'est, ce qui empêche le serveur
        de recevoir sa bibliothèque ; n'écrit que ce qui change."""
        with self.core.session() as s:
            stations = {i: d for i, d in s.execute(select(SyncStation.instance_id, SyncStation.device_id))}
        if not stations:
            return
        connections = (self.client.get("/rest/system/connections") or {}).get("connections") or {}
        stats = self.client.get("/rest/stats/device") or {}
        problems = {}  # lus avant d'ouvrir la base, qui n'attend pas le réseau
        for instance_id, device_id in stations.items():
            if (connections.get(device_id) or {}).get("connected"):
                try:
                    problems[instance_id] = self._library_problem(library_folder_id(instance_id))
                except Unavailable:  # relevé lent sur une grosse bibliothèque : on garde le précédent
                    pass
        with self.core.session() as s:
            for station in s.scalars(select(SyncStation)):
                if station.instance_id in problems and station.library_problem != problems[station.instance_id]:
                    station.library_problem = problems[station.instance_id]
                connected = bool((connections.get(station.device_id) or {}).get("connected"))
                seen = _seen_at((stats.get(station.device_id) or {}).get("lastSeen"))
                if station.connected != connected:
                    station.connected = connected
                if seen is not None and station.last_seen != seen:
                    station.last_seen = seen

    def _library_problem(self, folder_id: str) -> dict | None:
        """Écritures refusées et changements faits directement sur le serveur (homelab#537). En réception seule,
        Syncthing garde ces changements et ne reprend pas les fichiers : au propriétaire de décider, rien n'est annulé
        ici. Des nombres et un code, jamais un nom de fichier."""
        try:
            status = self.client.get("/rest/db/status", folder=folder_id) or {}
            errors = int(status.get("pullErrors") or 0)
            cause = None
            if status.get("error"):  # le dossier entier est arrêté (chemin ou marqueur absent…)
                cause = "stopped"
            elif errors:
                rows = (self.client.get("/rest/folder/errors", folder=folder_id, perpage=100) or {}).get("errors")
                cause = _cause([str(r.get("error") or "") for r in rows or []])
        except Rejected:  # dossier pas encore déclaré
            return None
        deleted = int(status.get("receiveOnlyChangedDeletes") or 0)
        changed = int(status.get("receiveOnlyChangedFiles") or 0)
        if not (cause or deleted or changed):
            return None
        return {"errors": errors, "cause": cause, "deleted": deleted, "changed": changed}

    def _owner_of(self, folder: dict) -> str | None:
        """L'instance d'un dossier de Syncthing géré ici, ou None."""
        if m := _FOLDER.match(folder["id"]):
            return m.group(1)
        path = PurePosixPath(folder.get("path") or "")
        roots = (PurePosixPath(self.settings.inbox), PurePosixPath(self.settings.instances))
        if path.parent.parent in roots and str(folder.get("label") or "").startswith(LABEL):
            return path.parent.name
        return None

    # --- ce qui vient des téléphones ------------------------------------------------------------------------------
    def discover(self) -> None:
        """Associe les téléphones attendus et accepte les partages qu'ils proposent. N'écrit que s'il y a du nouveau ;
        l'application suit dans le même tour (`run_once`)."""
        with self.core.session() as s:
            waiting = s.scalar(select(SyncPairing.user_id).limit(1)) is not None
            known = s.scalar(select(SyncDevice.device_id).limit(1)) is not None
        if not (waiting or known):
            return
        if self.server_id is None:
            self.check()
        if waiting:
            self._pair(self.client.get("/rest/cluster/pending/devices") or {})
        self._accept(self.client.get("/rest/cluster/pending/folders") or {})

    def _enabled(self, s, instance_id: str) -> bool:
        row, record = s.get(SyncInstance, instance_id), s.get(InstanceRecord, instance_id)
        return bool(row and row.enabled and record and record.disabled_at is None)

    def _pair(self, seen: dict) -> None:
        phones = {}
        for raw, info in seen.items():
            try:
                phones[canonical(raw)] = info or {}
            except ValueError:
                continue
        with self.core.session() as s:
            for p in list(s.scalars(select(SyncPairing))):
                user = s.get(User, p.user_id)
                if p.expires_at <= self.now() or user is None or not _may_import(user, p.instance_id):
                    s.delete(p)
                    continue
                found = [d for d in phones if d.startswith(p.code)]
                if not found:
                    continue  # le téléphone ne s'est pas encore présenté
                if not self._enabled(s, p.instance_id):
                    error = "sync_disabled"
                elif len(found) > 1:
                    error = "pairing_ambiguous"
                elif s.get(SyncDevice, found[0]) is not None or s.scalar(  # sert déjà, ici ou ailleurs : sans dire où
                    select(SyncStation.instance_id).where(SyncStation.device_id == found[0])
                ):
                    error = "device_taken"
                elif s.scalar(select(SyncDevice.device_id).where(SyncDevice.user_id == user.id).limit(1)) is not None:
                    error = "phone_already_linked"
                elif (
                    s.scalar(select(func.count()).where(SyncDevice.instance_id == p.instance_id)) or 0
                ) >= MAX_DEVICES:
                    error = "too_many_devices"
                else:
                    phone = found[0]
                    name = one_line(str(phones[phone].get("name") or ""), 60) or "Téléphone"
                    s.add(
                        SyncDevice(
                            device_id=phone,
                            instance_id=p.instance_id,
                            user_id=user.id,
                            name=name,
                            added_at=self.now(),
                        )
                    )
                    s.delete(p)
                    s.flush()
                    summary = f"téléphone « {name} » associé ({phone[:7]})"
                    request_reconcile(s, p.instance_id, summary, kind=DEVICE, user_id=user.id)
                    continue
                if p.error != error:
                    p.error = error

    def _accept(self, offered: dict) -> None:
        by_phone: dict[str, list[tuple[str, dict]]] = {}
        for fid, body in offered.items():
            for phone, offer in ((body or {}).get("offeredBy") or {}).items():
                by_phone.setdefault(phone, []).append((fid, offer or {}))
        # identifiants déjà dans Syncthing : lus avant d'ouvrir la base, qui n'attend pas le réseau
        taken = {f["id"] for f in self.client.get("/rest/config/folders") or []} if by_phone else set()
        with self.core.session() as s:
            q = select(SyncDevice, User).join(User, User.id == SyncDevice.user_id)
            for device, user in s.execute(q).all():
                problems = []
                if self._enabled(s, device.instance_id) and _may_import(user, device.instance_id):
                    for fid, offer in sorted(by_phone.get(device.device_id, []), key=lambda x: x[0]):
                        label = clean_label(str(offer.get("label") or fid))
                        row = s.scalar(select(SyncFolder).where(SyncFolder.remote_id == fid))
                        if row is not None and row.device_id == device.device_id:
                            continue  # déjà accepté, ou retiré par son utilisateur
                        active = select(func.count()).where(
                            SyncFolder.device_id == device.device_id, SyncFolder.removed_at.is_(None)
                        )
                        if not _REMOTE_ID.match(fid) or row is not None or fid in taken or _reserved(fid):
                            problems.append(f"« {label} » : identifiant déjà pris ou invalide, recréez ce partage")
                        elif offer.get("receiveEncrypted"):
                            problems.append(f"« {label} » : partage chiffré, retirez son mot de passe")
                        elif s.scalar(active) >= MAX_FOLDERS:
                            problems.append(f"« {label} » : plus de {MAX_FOLDERS} partages")
                        else:
                            s.add(
                                SyncFolder(
                                    instance_id=device.instance_id,
                                    user_id=user.id,
                                    device_id=device.device_id,
                                    label=label,
                                    dirname=self._free_dirname(s, device.instance_id, f"{user.username} - {label}"),
                                    created_at=self.now(),
                                    remote_id=fid,
                                )
                            )
                            s.flush()
                            summary = f"partage « {label} » reçu du téléphone « {device.name} »"
                            request_reconcile(s, device.instance_id, summary, kind=FOLDER, user_id=user.id)
                error = " ; ".join(problems)[:300] or None
                if device.error != error:
                    device.error = error

    @staticmethod
    def _free_dirname(s, instance_id: str, wanted: str) -> str:
        name, n = wanted, 1
        while s.scalar(select(SyncFolder.id).where(SyncFolder.instance_id == instance_id, SyncFolder.dirname == name)):
            n += 1
            name = f"{wanted} ({n})"
        return name

    # --- application --------------------------------------------------------------------------------------------
    def reconcile(self, instance_ids: list[str] | None = None) -> dict[str, list[str]]:
        """Fait converger Syncthing pour ces instances (toutes celles qu'il connaît ou que la base nomme, si None).
        Renvoie, par instance, ce qui a été refusé. Lève `Unavailable` / `KeyRefused` sans rien marquer."""
        with self._lock:
            if self.server_id is None:
                self.check()
            folders = {f["id"]: f for f in self.client.get("/rest/config/folders") or []}
            devices = {d["deviceID"]: d for d in self.client.get("/rest/config/devices") or []}
            ours = {fid: owner for fid, f in folders.items() if (owner := self._owner_of(f))}
            if instance_ids is None:
                with self.core.session() as s:
                    instance_ids = sorted(
                        set(ours.values())
                        | set(s.scalars(select(SyncInstance.instance_id)))
                        | set(s.scalars(select(SyncDevice.instance_id)))
                        | set(s.scalars(select(SyncStation.instance_id)))
                    )
            out = {}
            for instance_id in instance_ids:
                try:
                    out[instance_id] = self._apply(instance_id, folders, devices, ours)
                except Rejected as e:  # refus de Syncthing pour cette instance : les autres continuent
                    out[instance_id] = [f"refusé par Syncthing : {e}"]
            return out

    def _apply(self, instance_id: str, folders: dict, devices: dict, ours: dict) -> list[str]:
        w = self.wanted(instance_id)
        prefix = device_name(instance_id, "")
        new_devices, changed = [], False
        # 1. les appareils d'abord : un appareil inconnu serait retiré du dossier sans erreur (ensureExistingDevices)
        for phone, name in w.devices.items():
            current = devices.get(phone)
            if current is None or current.get("name") != name:
                body = {
                    "deviceID": phone,
                    "name": name,
                    "addresses": ["dynamic"],
                    "introducer": False,
                    "autoAcceptFolders": False,
                    "paused": False,
                }
                self.client.post("/rest/config/devices", body)
                devices[phone], changed = body, True
                if current is None and phone != w.station:
                    new_devices.append(phone)
        # 2. dossiers voulus : dossier hôte créé ici (même utilisateur que Galadriel), puis config de Syncthing
        for dirname in w.dirs:
            (self.inbox_host / instance_id / dirname).mkdir(parents=True, exist_ok=True)
        if w.atelier:
            write_ignores(self.inbox_host / instance_id / ATELIER_DIR)
        if w.library and not self._library_seen(instance_id):
            w.folders.pop(library_folder_id(instance_id))
            w.refused.append(
                f"Syncthing ne voit pas {self.settings.instances}/{instance_id}/library : le volume des instances "
                "manque au service syncthing (compose)"
            )
        elif w.library:
            write_ignores(self.library_host(instance_id), LIBRARY_IGNORES)
        for fid, body in w.folders.items():
            current = folders.get(fid)
            if current is not None and ours.get(fid) != instance_id:
                w.refused.append(f"{fid} : identifiant déjà pris par un autre dossier du serveur")
                continue
            if current is None or not _same_folder(current, body):
                self.client.post("/rest/config/folders", body)
                changed = True
        # 3. ce qui n'est plus voulu
        for fid, owner in list(ours.items()):
            if owner == instance_id and fid not in w.folders:
                self.client.delete_folder(fid)
                folders.pop(fid, None)
                ours.pop(fid)
        if changed:  # relu tel que Syncthing l'a gardé
            folders.update({f["id"]: f for f in self.client.get("/rest/config/folders") or []})
        used = {d["deviceID"] for f in folders.values() for d in f.get("devices", [])}
        for phone, device in list(devices.items()):
            if (device.get("name") or "").startswith(prefix) and phone not in w.devices and phone not in used:
                self.client.delete(f"/rest/config/devices/{phone}")
                devices.pop(phone)
        # 4. vérification : Syncthing a-t-il gardé le téléphone dans chaque dossier ?
        problems = list(w.refused)
        for fid, body in w.folders.items():
            got = {d["deviceID"] for d in folders.get(fid, {}).get("devices", [])}
            want = {d["deviceID"] for d in body["devices"]}
            if missing := want - got:
                who = "le PC" if missing == {w.station} else "le téléphone"
                problems.append(f"{fid} : Syncthing n'a pas gardé {who} dans le dossier")
        if new_devices:
            self._tell_owners(instance_id, new_devices, w)
        return problems

    def _tell_owners(self, instance_id: str, phones: list[str], w: Wanted) -> None:
        """Un téléphone ouvre l'accès à la boîte d'arrivée : tous les propriétaires en sont prévenus, même si la
        demande a été déposée par une session volée."""
        with self.core.session() as s:
            owners = list(
                s.scalars(select(User).where(User.instance_id == instance_id, User.profile == UserProfile.OWNER))
            )
            for phone in phones:
                device = s.get(SyncDevice, phone)
                by = s.get(User, w.added_by.get(phone)) if w.added_by.get(phone) else None
                params = {
                    "name": device.name if device else "",
                    "short": phone[:7],
                    "by": (by.name or by.username) if by else "",
                }
                for owner in owners:
                    enqueue(s, SYNC_DEVICE, owner, params, ref=f"sync:{phone[:7]}")

    # --- file ---------------------------------------------------------------------------------------------------
    def run_once(self, full: bool = False) -> int:
        """Relève ce que proposent les téléphones, puis traite les demandes en attente (et tout, si `full`). Renvoie
        le nombre de demandes traitées."""
        with self._lock:
            self.discover()
            done = self._run_requests(full)
            self.refresh_stations()
            return done

    def _run_requests(self, full: bool) -> int:
        with self.core.session() as s:
            pending = list(
                s.execute(
                    select(SyncRequest.id, SyncRequest.instance_id).where(
                        SyncRequest.status == SyncRequestStatus.PENDING
                    )
                ).all()
            )
        if not pending and not full:
            return 0
        by_instance: dict[str, list[int]] = {}
        for rid, iid in pending:
            by_instance.setdefault(iid, []).append(rid)
        results = self.reconcile(None if full else sorted(by_instance))
        now = self.now()
        with self.core.session() as s:
            for instance_id, problems in results.items():
                error = "; ".join(problems)[:300] or None
                row = s.get(SyncInstance, instance_id)
                if row is not None:
                    row.applied_at, row.error = now, error
                ids = by_instance.get(instance_id, [])
                if ids:
                    s.execute(
                        update(SyncRequest)
                        .where(SyncRequest.id.in_(ids))
                        .values(
                            status=SyncRequestStatus.FAILED if error else SyncRequestStatus.DONE,
                            done_at=now,
                            error=error,
                        )
                    )
            # demandes d'instances qui n'ont plus rien (ni état voulu, ni dossier) : traitées par le passage
            leftover = [rid for iid, ids in by_instance.items() if iid not in results for rid in ids]
            if leftover:
                s.execute(
                    update(SyncRequest)
                    .where(SyncRequest.id.in_(leftover))
                    .values(status=SyncRequestStatus.DONE, done_at=now)
                )
        if full:
            self._last_full = now
        return len(pending)

    # --- fil ----------------------------------------------------------------------------------------------------
    def start(self) -> None:
        if self._thread is not None:
            return
        if not self.settings.configured:
            self._publish(configured=False, error=None)
        self._thread = threading.Thread(target=self._loop, name="syncthing", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(2)

    def wake(self) -> None:
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            settings = self.settings
            if settings.configured and (self.paused_until is None or self.now() >= self.paused_until):
                try:
                    full = self._last_full is None or self.now() - self._last_full >= FULL
                    self.run_once(full=full)
                    self._failures, self.paused_until, self.last_error = 0, None, None
                except (Unavailable, KeyRefused, Rejected) as e:
                    if settings is self.settings:  # sinon l'erreur est celle de l'ancienne adresse
                        self._pause(str(e))
                except Exception as e:  # noqa: BLE001 - le fil continue quoi qu'il arrive
                    log.exception("synchro du téléphone : passage en erreur")
                    self._pause(f"erreur interne : {type(e).__name__}")
            self._wake.wait(POLL)
            self._wake.clear()

    def _pause(self, error: str) -> None:
        self.server_id = None  # relu au prochain essai : Syncthing a pu être réinstallé
        wait = RETRY[min(self._failures, len(RETRY) - 1)]
        self._failures += 1
        self.paused_until, self.last_error = self.now() + wait, error
        log.warning("synchro du téléphone suspendue %s : %s", wait, error)


def _cause(errors: list[str]) -> str:
    """Le code de `CAUSES` le plus fréquent ; `other` si aucun ne convient."""
    count = {code: sum(any(w in e.lower() for w in words) for e in errors) for code, words in CAUSES}
    best = max(count, key=lambda code: count[code])
    return best if count[best] else "other"


def _seen_at(value: str | None) -> datetime | None:
    """`lastSeen` de Syncthing (RFC 3339) en UTC sans fuseau, à la minute ; None s'il n'a jamais vu l'appareil."""
    try:
        at = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if at.year < 2000:  # « 1970-01-01T00:00:00Z » : jamais vu
        return None
    if at.tzinfo is not None:
        at = at.astimezone(UTC).replace(tzinfo=None)
    return at.replace(second=0, microsecond=0)


def _may_import(user: User, instance_id: str) -> bool:
    return user.instance_id == instance_id and user.profile in (UserProfile.OWNER, UserProfile.OPERATOR)


def _reserved(fid: str) -> bool:
    """Identifiant de la forme de ceux que la console crée elle-même (atelier, bibliothèque) : refusé à un téléphone."""
    return fid.startswith("galadriel.") and fid.endswith((".atelier", ".library"))


def write_ignores(folder: Path, patterns: list[str] = ATELIER_IGNORES) -> None:
    """`.stignore` d'un dossier partagé avec le PC (`ATELIER_IGNORES`, `LIBRARY_IGNORES`), réécrit seulement s'il
    diffère ; dossier créé au besoin."""
    folder.mkdir(parents=True, exist_ok=True)
    wanted = "\n".join(patterns) + "\n"
    target = folder / ".stignore"
    try:
        if target.read_text(encoding="utf-8") == wanted:
            return
    except OSError:
        pass
    tmp = folder / ".stignore.tmp"  # ignoré lui-même (`.*.tmp`)
    tmp.write_text(wanted, encoding="utf-8")
    tmp.replace(target)


def _same_folder(current: dict, wanted: dict) -> bool:
    if any(current.get(k) != wanted[k] for k in ("path", "type", "label", "paused")):
        return False
    if "versioning" in wanted:
        have, want = current.get("versioning") or {}, wanted["versioning"]
        if have.get("type") != want["type"] or (have.get("params") or {}) != want["params"]:
            return False
    have = {d.get("deviceID") for d in current.get("devices", [])}
    return {d["deviceID"] for d in wanted["devices"]} <= have and len(have) <= len(wanted["devices"]) + 1
