"""Routes de l'instance pour la synchro du téléphone (homelab#471) : `/api/sync*`, classées dans `auth/policy.py`.

L'instance vient de l'application (une par instance), jamais du corps d'une requête.
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..atelier.transfer import Transfer
from ..auth.api import CurrentUser, http_error
from ..auth.sessions import AuthError
from ..db.core import User
from ..instance import InstancePaths
from ..library import writer
from ..library.publish import snapshot
from . import realign
from .requests import SyncSettings


class Enabled(BaseModel):
    enabled: bool


class Pairing(BaseModel):
    code: str = Field(max_length=16)  # début de l'identifiant du téléphone


class Pair(BaseModel):
    device_id: str = Field(max_length=80)  # identifiant de l'appareil Syncthing du PC
    name: str = Field(default="", max_length=60)
    replace: bool = False  # remplacer un autre PC déjà déclaré (PC réinstallé : nouvel identifiant)
    password: str | None = Field(default=None, max_length=200)  # redemandé pour un remplacement, jamais gardé


class Aside(BaseModel):
    """Fichiers à ranger dans la corbeille, tels que `GET /api/sync/station/files` les a donnés (homelab#518)."""

    atelier: dict[str, tuple[int, int]] = Field(default_factory=dict)  # chemin relatif -> [taille, mtime_ns]
    library: dict[str, tuple[int, int]] = Field(default_factory=dict)


class StationSettings(BaseModel):
    transfer_delay: int = Field(ge=0, le=7 * 24 * 3600)  # secondes


def create_router(
    sync: SyncSettings,
    transfer: Transfer | None = None,
    frozen: Callable[[], bool] = lambda: False,
    paths: InstancePaths | None = None,
    factor_is_recent: Callable[[User, str | None], bool] = lambda user, session_id: False,
) -> APIRouter:
    """Chaque changement est une `SyncRequest`, que le journal de l'instance montre (`overview.py`). `frozen` : une
    sauvegarde est en cours (homelab#462) ; le PC n'en publie pas la bibliothèque pendant ce temps (homelab#508)."""
    router = APIRouter()

    def run(fn) -> None:
        try:
            fn()
        except AuthError as e:
            raise http_error(e) from None

    @router.get("/api/sync")
    def view(user: CurrentUser):
        """Le téléphone du compte connecté et ses partages."""
        return sync.view(user)

    @router.post("/api/sync/pairing", status_code=201)
    def start_pairing(body: Pairing, user: CurrentUser):
        run(lambda: sync.start_pairing(user, body.code))
        return sync.view(user)

    @router.delete("/api/sync/pairing")
    def cancel_pairing(user: CurrentUser):
        sync.cancel_pairing(user)
        return sync.view(user)

    @router.delete("/api/sync/devices/{device_id}")
    def remove_device(device_id: str, user: CurrentUser):
        run(lambda: sync.remove_device(user, device_id))
        return sync.view(user)

    @router.delete("/api/sync/folders/{sync_folder}")
    def remove_folder(sync_folder: int, user: CurrentUser):
        run(lambda: sync.set_folder_removed(user, sync_folder, True))
        return sync.view(user)

    @router.post("/api/sync/folders/{sync_folder}/accept")
    def accept_folder(sync_folder: int, user: CurrentUser):
        run(lambda: sync.set_folder_removed(user, sync_folder, False))
        return sync.view(user)

    @router.get("/api/settings/sync")
    def overview():
        """Tous les téléphones de l'instance (propriétaire)."""
        return sync.overview()

    @router.put("/api/settings/sync")
    def set_enabled(body: Enabled, user: CurrentUser):
        run(lambda: sync.set_enabled(user, body.enabled))
        return sync.overview()

    # --- poste GalWin (homelab#507) : niveau `station`, jeton du poste ou session du propriétaire ---
    def station_view() -> dict:
        out = sync.station()
        out["transfer"] = transfer.status() if transfer is not None else None
        out["backup_in_progress"] = frozen()
        out["server_id"] = realign.server_id(paths.state) if paths is not None else None
        return out

    def files_of_station() -> InstancePaths:
        if paths is None or sync.station()["station"] is None:
            raise HTTPException(409, "station_not_found")
        return paths

    @router.get("/api/sync/station")
    def station():
        """Le PC GalWin de l'instance : connexion, ID du serveur, dossiers atelier et bibliothèque, dernier transfert,
        ce qui attend dans la boîte d'arrivée (`inbox`, des nombres seulement), sauvegarde en cours."""
        out = station_view()
        pc = out["station"]
        out["inbox"] = transfer.waiting(pc["transfer_delay"]) if transfer is not None and pc is not None else None
        return out

    @router.post("/api/sync/station/pair")
    def pair(body: Pair, request: Request, user: CurrentUser):
        """Appairage en un appel : le PC donne l'ID de son Syncthing et un nom, le serveur répond avec le sien, le
        dossier atelier à accepter, et un jeton de poste (`token`, montré cette fois seulement). Ce jeton dispense
        ensuite de tout : avec la session d'un compte à double authentification, un code récent est exigé
        (homelab#419)."""
        by_station = bool(getattr(request.state, "station", False))
        if not by_station and user.totp_enabled_at is not None and not factor_is_recent(user, request.state.session_id):
            raise HTTPException(403, "second_factor_required")
        token = None

        def do() -> None:
            nonlocal token
            token = sync.pair(
                user,
                body.device_id,
                body.name,
                replace=body.replace,
                password=body.password,
                by_station=by_station,
            )

        run(do)
        return {**station_view(), "token": token}

    @router.post("/api/sync/station/process", status_code=202)
    def process():
        """« Traiter maintenant » : la boîte d'arrivée part dans l'atelier sans attendre le délai (la stabilité de
        30 s reste). Suivi dans `transfer` de `GET /api/sync/station`."""
        if transfer is None or sync.station()["station"] is None:
            raise HTTPException(409, "station_not_found")
        started = transfer.start()
        return {**transfer.status(), "started": started}

    @router.get("/api/sync/station/files")
    def files():
        """Ce que le serveur a, pour qu'un PC relié de nouveau compare avant que Syncthing reprenne (homelab#518)."""
        p = files_of_station()
        return {"atelier": realign.atelier_files(p.atelier), "library": snapshot(p.library)}

    @router.post("/api/sync/station/aside")
    def aside(body: Aside):
        """Range dans la corbeille de Syncthing (30 jours) les fichiers que le PC n'a plus ou a changés pendant la
        coupure. `changed` : ceux qui ne sont plus tels que listés, laissés en place."""
        p = files_of_station()
        done, changed = 0, []
        for root, wanted in ((p.atelier, body.atelier), (p.library, body.library)):
            if not wanted:
                continue
            with writer.write_lock(p.library):
                present = realign.atelier_files(root) if root == p.atelier else snapshot(root)["files"]
                n, left = realign.set_aside(root, {rel: list(sig) for rel, sig in wanted.items()}, present)
            done, changed = done + n, changed + left
        return {"aside": done, "changed": changed}

    @router.patch("/api/sync/station")
    def station_settings(body: StationSettings, user: CurrentUser):
        run(lambda: sync.set_transfer_delay(user, body.transfer_delay))
        return station_view()

    @router.delete("/api/sync/station")
    def remove_station(user: CurrentUser):
        """Retire le PC et révoque son jeton : par le propriétaire, ou par le PC lui-même (« Délier ce PC »)."""
        run(lambda: sync.remove_station(user))
        return station_view()

    return router
