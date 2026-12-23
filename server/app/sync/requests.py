"""Côté instance : l'état voulu de la synchro du téléphone et les demandes à la console (homelab#471).

Chaque changement écrit l'état voulu **et** une `SyncRequest` dans la même transaction : la console ne lit que la base
commune, comme pour les e-mails. Rien ici ne parle à Syncthing ni ne connaît un chemin du serveur.

Un compte a **un téléphone** au plus. Il l'associe en donnant le début de son identifiant (`SyncPairing`) ; ensuite tout
se fait sur le téléphone, où chaque répertoire partagé avec le serveur est accepté par la console (`worker.discover`).

Droits (vérifiés ici, en plus de `policy.py`) : le propriétaire active ou coupe la synchro de son instance ; le
propriétaire et les opérateurs associent **leur** téléphone ; le propriétaire peut retirer ceux des autres. Un lecteur
n'importe pas, il n'a pas de téléphone ici.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..auth.sessions import AuthError
from ..db import Database
from ..db.core import (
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
from ..mail.templates import one_line
from .device_id import canonical

ENABLE, DISABLE, DEVICE, FOLDER, RECONCILE, STATION = "enable", "disable", "device", "folder", "reconcile", "station"
KINDS = {ENABLE, DISABLE, DEVICE, FOLDER, RECONCILE, STATION}

MAX_DEVICES = 10  # téléphones par instance
MAX_FOLDERS = 20  # partages par téléphone
MAX_REQUESTS_PER_HOUR = 30  # par instance
PAIRING_TTL = timedelta(minutes=15)

# Début de l'identifiant d'un téléphone : 4 caractères suffisent, jusqu'à 7 si deux téléphones commencent pareil.
_CODE = re.compile(r"^[A-Z2-7]{4,7}$")


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def clean_code(value: str) -> str | None:
    """Début d'identifiant saisi à la main : mêmes confusions permises que dans Syncthing (0/O, 1/I, 8/B)."""
    code = (value or "").strip().replace("-", "").upper().replace("0", "O").replace("1", "I").replace("8", "B")
    return code if _CODE.match(code) else None


def clean_label(value: str) -> str:
    """Nom donné sur le téléphone, ramené à ce qui peut nommer un lot (`<identifiant> - <libellé>`)."""
    kept = re.sub(r"[^\w .'()-]", " ", unicodedata.normalize("NFC", value or ""))
    return " ".join(kept.split()).strip(" .-'")[:40].strip() or "Photos"


def server_state(core: Database) -> SyncState | None:
    with core.session() as s:
        state = s.get(SyncState, 1)
        if state is not None:
            s.expunge(state)
        return state


def available(state: SyncState | None) -> bool:
    """La console a reçu l'adresse et la clé de Syncthing, et a lu l'ID du serveur."""
    return state is not None and state.configured and bool(state.server_device_id)


def _request(s: Session, instance_id: str, kind: str, summary: str, user: User | None) -> None:
    since = utcnow() - timedelta(hours=1)
    recent = s.scalar(
        select(func.count()).where(SyncRequest.instance_id == instance_id, SyncRequest.created_at > since)
    )
    if recent >= MAX_REQUESTS_PER_HOUR:
        raise AuthError("sync_too_many_requests", 429, retry_after=600)
    s.add(
        SyncRequest(
            instance_id=instance_id,
            kind=kind,
            summary=one_line(summary, 200),
            user_id=user.id if user else None,
            status=SyncRequestStatus.PENDING,
            created_at=utcnow(),
        )
    )


def request_reconcile(
    s: Session, instance_id: str, summary: str, *, kind: str = RECONCILE, user_id: int | None = None
) -> None:
    """Réveille la console pour une instance (compte supprimé, partage proposé par un téléphone…), sans plafond : ce
    n'est pas une requête de l'interface."""
    s.add(
        SyncRequest(
            instance_id=instance_id,
            kind=kind,
            summary=one_line(summary, 200),
            user_id=user_id,
            status=SyncRequestStatus.PENDING,
            created_at=utcnow(),
        )
    )


class SyncSettings:
    """La synchro d'UNE instance, vue de cette instance."""

    def __init__(self, core: Database, instance_id: str):
        self.core, self.instance = core, instance_id

    # --- lecture ---
    def view(self, user: User) -> dict:
        """La synchro vue d'un compte : son téléphone, ses partages, l'association en cours."""
        state = server_state(self.core)
        with self.core.session() as s:
            row = s.get(SyncInstance, self.instance)
            pairing = s.get(SyncPairing, user.id)
            return {
                **self._state(s, state, row),
                "pairing": {"code": pairing.code, "expires_at": pairing.expires_at, "error": pairing.error}
                if pairing is not None and pairing.expires_at > utcnow()
                else None,
                "devices": self._devices(s, SyncDevice.user_id == user.id),
            }

    def overview(self) -> dict:
        """La synchro de l'instance (propriétaire) : réglage, dernière application, tous les téléphones."""
        state = server_state(self.core)
        with self.core.session() as s:
            row = s.get(SyncInstance, self.instance)
            return {
                **self._state(s, state, row),
                "applied_at": row.applied_at if row else None,
                "error": row.error if row else None,
                "devices": self._devices(s),
            }

    def _state(self, s: Session, state: SyncState | None, row: SyncInstance | None) -> dict:
        pending = select(func.count()).where(
            SyncRequest.instance_id == self.instance, SyncRequest.status == SyncRequestStatus.PENDING
        )
        return {
            "available": available(state),
            "server_device_id": state.server_device_id if available(state) else None,
            "enabled": bool(row and row.enabled),
            "pending": s.scalar(pending),
        }

    def _devices(self, s: Session, *where) -> list[dict]:
        q = (
            select(SyncDevice, User)
            .join(User, User.id == SyncDevice.user_id)
            .where(SyncDevice.instance_id == self.instance, *where)
            .order_by(SyncDevice.added_at)
        )
        folders: dict[str, list[SyncFolder]] = {}
        for f in s.scalars(select(SyncFolder).where(SyncFolder.instance_id == self.instance).order_by(SyncFolder.id)):
            folders.setdefault(f.device_id, []).append(f)
        return [
            {
                "device_id": d.device_id,
                "name": d.name,
                "user": u.name or u.username,
                "added_at": d.added_at,
                "error": d.error,
                "folders": [
                    {"id": f.id, "label": f.label, "lot": f.dirname, "removed": f.removed_at is not None}
                    for f in folders.get(d.device_id, [])
                ],
            }
            for d, u in s.execute(q).all()
        ]

    # --- écritures ---
    def set_enabled(self, user: User, enabled: bool) -> None:
        if user.profile is not UserProfile.OWNER:
            raise AuthError("forbidden", 403)
        if enabled and not available(server_state(self.core)):
            raise AuthError("sync_unavailable", 409)
        with self.core.session() as s:
            row = s.get(SyncInstance, self.instance)
            if row is None:
                row = SyncInstance(instance_id=self.instance, enabled=False, updated_at=utcnow())
                s.add(row)
            if row.enabled == enabled:
                return
            row.enabled, row.updated_at = enabled, utcnow()
            _request(
                s,
                self.instance,
                ENABLE if enabled else DISABLE,
                "synchro activée" if enabled else "synchro coupée",
                user,
            )

    def start_pairing(self, user: User, code: str) -> None:
        """Demande à la console d'associer le téléphone dont l'identifiant commence ainsi."""
        self._importer(user)
        prefix = clean_code(code)
        if prefix is None:
            raise AuthError("invalid_pairing_code", 422)
        if not available(server_state(self.core)):
            raise AuthError("sync_unavailable", 409)
        with self.core.session() as s:
            row = s.get(SyncInstance, self.instance)
            if row is None or not row.enabled:
                raise AuthError("sync_disabled", 409)
            if s.scalar(select(SyncDevice.device_id).where(SyncDevice.user_id == user.id).limit(1)) is not None:
                raise AuthError("phone_already_linked", 409)
            now = utcnow()
            # le plafond horaire vaut aussi ici : deviner le début de l'identifiant d'un téléphone en attente
            _request(s, self.instance, DEVICE, f"association d'un téléphone demandée ({prefix}…)", user)
            s.merge(
                SyncPairing(
                    user_id=user.id,
                    instance_id=self.instance,
                    code=prefix,
                    created_at=now,
                    expires_at=now + PAIRING_TTL,
                    error=None,
                )
            )

    def cancel_pairing(self, user: User) -> None:
        with self.core.session() as s:
            row = s.get(SyncPairing, user.id)
            if row is not None:
                s.delete(row)

    def remove_device(self, user: User, device_id: str) -> None:
        with self.core.session() as s:
            device = self._device(s, user, device_id)
            s.delete(device)  # ses partages suivent (clé étrangère)
            _request(s, self.instance, DEVICE, f"téléphone « {device.name} » retiré ({device.device_id[:7]})", user)

    def set_folder_removed(self, user: User, folder: int, removed: bool) -> None:
        """Retire un partage (la boîte d'arrivée ne change pas) ou le reprend."""
        self._importer(user)
        with self.core.session() as s:
            row = s.get(SyncFolder, folder)
            if row is None or row.instance_id != self.instance:
                raise AuthError("folder_not_found", 404)
            if row.user_id != user.id and user.profile is not UserProfile.OWNER:
                raise AuthError("folder_not_found", 404)
            if (row.removed_at is not None) == removed:
                return
            if not removed:
                active = select(func.count()).where(
                    SyncFolder.device_id == row.device_id, SyncFolder.removed_at.is_(None)
                )
                if s.scalar(active) >= MAX_FOLDERS:
                    raise AuthError("too_many_folders", 409)
            row.removed_at = utcnow() if removed else None
            what = "retiré" if removed else "repris"
            _request(s, self.instance, FOLDER, f"partage « {row.label} » {what}", user)

    # --- poste GalWin (homelab#507) ---
    def station(self) -> dict:
        """Le PC GalWin de l'instance et ce qui lui est partagé : les dossiers des téléphones, avec leur identifiant
        Syncthing (à accepter sur le PC) et leur dossier dans la boîte d'arrivée."""
        state = server_state(self.core)
        with self.core.session() as s:
            row = s.get(SyncInstance, self.instance)
            station = s.get(SyncStation, self.instance)
            folders = []
            if station is not None and row is not None and row.enabled:
                q = select(SyncFolder).where(SyncFolder.instance_id == self.instance, SyncFolder.removed_at.is_(None))
                folders = [
                    {"id": f.remote_id, "label": f.label, "lot": f.dirname}
                    for f in s.scalars(q.order_by(SyncFolder.id))
                ]
            return {
                **self._state(s, state, row),
                "applied_at": row.applied_at if row else None,
                "error": row.error if row else None,
                # aucune adresse du serveur n'est connue de l'instance : le PC le trouve par la découverte de Syncthing
                "server_addresses": ["dynamic"],
                "station": {
                    "device_id": station.device_id,
                    "name": station.name,
                    "added_at": station.added_at,
                    "connected": station.connected,
                    "last_seen": station.last_seen,
                }
                if station is not None
                else None,
                "folders": folders,
            }

    def set_station(self, user: User, device_id: str, name: str, replace: bool) -> None:
        """Déclare le PC de l'instance. Un autre PC déjà déclaré n'est remplacé que sur demande explicite."""
        self._owner(user)
        try:
            device = canonical(device_id)
        except ValueError:
            raise AuthError("invalid_device_id", 422) from None
        state = server_state(self.core)
        if not available(state):
            raise AuthError("sync_unavailable", 409)
        name = one_line(name, 60).strip() or "PC"
        with self.core.session() as s:
            row = s.get(SyncInstance, self.instance)
            if row is None or not row.enabled:
                raise AuthError("sync_disabled", 409)
            current = s.get(SyncStation, self.instance)
            if current is not None and current.device_id != device and not replace:
                raise AuthError("station_exists", 409)
            if current is not None and current.device_id == device and current.name == name:
                return
            # sert déjà de serveur, de téléphone ou au PC d'une autre instance : sans dire où
            elsewhere = select(SyncStation.instance_id).where(
                SyncStation.device_id == device, SyncStation.instance_id != self.instance
            )
            if device == state.server_device_id or s.get(SyncDevice, device) or s.scalar(elsewhere):
                raise AuthError("device_taken", 409)
            if current is None or current.device_id != device:
                if current is not None:
                    s.delete(current)
                    s.flush()
                s.add(
                    SyncStation(
                        instance_id=self.instance, device_id=device, user_id=user.id, name=name, added_at=utcnow()
                    )
                )
            else:
                current.name, current.user_id = name, user.id
            _request(s, self.instance, STATION, f"poste GalWin « {name} » déclaré ({device[:7]})", user)

    def remove_station(self, user: User) -> None:
        self._owner(user)
        with self.core.session() as s:
            current = s.get(SyncStation, self.instance)
            if current is None:
                raise AuthError("station_not_found", 404)
            s.delete(current)
            summary = f"poste GalWin « {current.name} » retiré ({current.device_id[:7]})"
            _request(s, self.instance, STATION, summary, user)

    # --- outils ---
    @staticmethod
    def _owner(user: User) -> None:
        if user.profile is not UserProfile.OWNER:
            raise AuthError("forbidden", 403)

    @staticmethod
    def _importer(user: User) -> None:
        if user.profile not in (UserProfile.OWNER, UserProfile.OPERATOR):
            raise AuthError("forbidden", 403)

    def _device(self, s: Session, user: User, device_id: str) -> SyncDevice:
        """Un téléphone de CETTE instance : le sien, ou n'importe lequel pour le propriétaire."""
        self._importer(user)
        try:
            device = s.get(SyncDevice, canonical(device_id))
        except ValueError:
            device = None
        if device is None or device.instance_id != self.instance:
            raise AuthError("device_not_found", 404)
        if device.user_id != user.id and user.profile is not UserProfile.OWNER:
            raise AuthError("device_not_found", 404)
        return device
