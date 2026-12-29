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

import hashlib
import re
import secrets
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..atelier.transfer import DELAY
from ..auth.sessions import AuthError
from ..db import Database
from ..db.core import (
    INSTANCE_ID,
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
from ..mail.queue import enqueue
from ..mail.templates import SYNC_STATION, one_line
from .device_id import canonical

ENABLE, DISABLE, DEVICE, FOLDER, RECONCILE, STATION = "enable", "disable", "device", "folder", "reconcile", "station"
KINDS = {ENABLE, DISABLE, DEVICE, FOLDER, RECONCILE, STATION}

MAX_DEVICES = 10  # téléphones par instance
MAX_FOLDERS = 20  # partages par téléphone
MAX_REQUESTS_PER_HOUR = 30  # par instance
PAIRING_TTL = timedelta(minutes=15)

# Début de l'identifiant d'un téléphone : 4 caractères suffisent, jusqu'à 7 si deux téléphones commencent pareil.
_CODE = re.compile(r"^[A-Z2-7]{4,7}$")


# Poste GalWin (homelab#507) : son jeton nomme l'instance (aiguillage du hub), le secret fait foi.
TOKEN_PREFIX = "galwin"
ATELIER_LABEL = "Galadriel · atelier"
LIBRARY_LABEL = "Galadriel · bibliothèque"


def atelier_folder_id(instance_id: str) -> str:
    """Identifiant, dans Syncthing, du dossier atelier de l'instance (le même sur le serveur et le PC)."""
    return f"galadriel.{instance_id}.atelier"


def library_folder_id(instance_id: str) -> str:
    """Identifiant du dossier de la bibliothèque (homelab#508) : publiée par le PC (envoi seul), reçue par le serveur
    (réception seule)."""
    return f"galadriel.{instance_id}.library"


def station_token(instance_id: str) -> str:
    return f"{TOKEN_PREFIX}.{instance_id}.{secrets.token_urlsafe(32)}"


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_instance(token: str | None) -> str | None:
    """L'instance que nomme un jeton de poste, s'il en a la forme ; rien n'est vérifié d'autre."""
    prefix, _, rest = (token or "").partition(".")
    instance_id, _, secret = rest.partition(".")
    if prefix != TOKEN_PREFIX or not secret or len(token) > 200 or not INSTANCE_ID.match(instance_id):
        return None
    return instance_id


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

    def __init__(self, core: Database, instance_id: str, *, confirm: Callable[[User, str | None, str], None]):
        """`confirm(compte, mot de passe, code d'erreur)` : mot de passe redemandé, essais limités."""
        self._confirm = confirm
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
        """Le PC GalWin de l'instance et ce que Syncthing lui partage : le dossier atelier, en envoi-réception, et la
        bibliothèque, que le PC publie (homelab#508)."""
        state = server_state(self.core)
        with self.core.session() as s:
            row = s.get(SyncInstance, self.instance)
            station = s.get(SyncStation, self.instance)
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
                    "transfer_delay": station.transfer_delay,
                    "library_problem": station.library_problem,
                }
                if station is not None
                else None,
                "folder": {"id": atelier_folder_id(self.instance), "label": ATELIER_LABEL} if station else None,
                "library": {"id": library_folder_id(self.instance), "label": LIBRARY_LABEL} if station else None,
            }

    def pair(
        self, user: User, device_id: str, name: str, *, replace: bool = False, password: str | None = None,
        by_station: bool = False,
    ) -> str | None:  # fmt: skip
        """Appairage du PC (un seul par instance) ; rend un nouveau jeton de poste, ou None.

        Avec le jeton du poste (`by_station`) : seulement le même PC, sans nouveau jeton (son nom peut changer). Avec la
        session du propriétaire : le même PC reçoit un nouveau jeton (l'ancien est révoqué) ; un autre PC (réinstallé :
        nouvel identifiant Syncthing) n'en remplace un déclaré que sur demande explicite, mot de passe redonné. Chaque
        nouveau PC est signalé par e-mail à tous les propriétaires."""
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
            same = current is not None and current.device_id == device
            if by_station:
                if not same:
                    raise AuthError("password_required", 403)
                if current.name != name:
                    current.name = name
                    _request(s, self.instance, STATION, f"poste GalWin renommé « {name} » ({device[:7]})", user)
                return None
            if current is not None and not same:
                if not replace:
                    raise AuthError("station_exists", 409)
                self._confirm(user, password, "invalid_password")
            # sert déjà de serveur, de téléphone ou au PC d'une autre instance : sans dire où
            elsewhere = select(SyncStation.instance_id).where(
                SyncStation.device_id == device, SyncStation.instance_id != self.instance
            )
            if device == state.server_device_id or s.get(SyncDevice, device) or s.scalar(elsewhere):
                raise AuthError("device_taken", 409)
            token, now = station_token(self.instance), utcnow()
            if same:
                renamed = current.name != name
                current.name, current.user_id = name, user.id
                current.token_hash, current.token_at = token_hash(token), now
                summary = f"poste GalWin « {name} » : nouveau jeton ({device[:7]})"
                _request(s, self.instance, STATION if renamed else RECONCILE, summary, user)
                return token
            if current is not None:
                before = f"« {current.name} » ({current.device_id[:7]})"
                summary = f"poste GalWin {before} remplacé par « {name} » ({device[:7]})"
                s.delete(current)
                s.flush()
            else:
                summary = f"poste GalWin « {name} » déclaré ({device[:7]})"
            s.add(
                SyncStation(
                    instance_id=self.instance,
                    device_id=device,
                    user_id=user.id,
                    name=name,
                    added_at=now,
                    token_hash=token_hash(token),
                    token_at=now,
                    transfer_delay=current.transfer_delay if current is not None else DELAY,
                )
            )
            _request(s, self.instance, STATION, summary, user)
            self._tell_owners(s, name, device, user)
            return token

    def _tell_owners(self, s: Session, name: str, device: str, by: User) -> None:
        """Un PC reçoit l'atelier : tous les propriétaires en sont prévenus, même si la demande vient d'une session
        volée (comme pour un téléphone, `worker._tell_owners`)."""
        owners = s.scalars(select(User).where(User.instance_id == self.instance, User.profile == UserProfile.OWNER))
        params = {"name": name, "short": device[:7], "by": by.name or by.username}
        for owner in owners:
            enqueue(s, SYNC_STATION, owner, params, ref=f"station:{device[:7]}")

    def station_user(self, token: str) -> User | None:
        """Le propriétaire au nom duquel agit le poste de ce jeton, ou None (jeton inconnu, révoqué, ou compte qui n'est
        plus propriétaire de l'instance)."""
        if token_instance(token) != self.instance:
            return None
        with self.core.session() as s:
            station = s.scalar(
                select(SyncStation).where(
                    SyncStation.instance_id == self.instance, SyncStation.token_hash == token_hash(token)
                )
            )
            user = s.get(User, station.user_id) if station is not None else None
            if user is None or user.instance_id != self.instance or user.profile is not UserProfile.OWNER:
                return None
            s.expunge(user)
            return user

    def set_transfer_delay(self, user: User, seconds: int) -> None:
        self._owner(user)
        with self.core.session() as s:
            current = s.get(SyncStation, self.instance)
            if current is None:
                raise AuthError("station_not_found", 404)
            current.transfer_delay = seconds

    def remove_station(self, user: User) -> None:
        """Retire le PC : son jeton est révoqué, la console lui retire le dossier atelier."""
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
