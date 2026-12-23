"""Routes de l'instance pour la synchro du téléphone (homelab#471) : `/api/sync*`, classées dans `auth/policy.py`.

L'instance vient de l'application (une par instance), jamais du corps d'une requête.
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

from ..auth.api import CurrentUser, http_error
from ..auth.sessions import AuthError
from .requests import SyncSettings


class Enabled(BaseModel):
    enabled: bool


class Pairing(BaseModel):
    code: str = Field(max_length=16)  # début de l'identifiant du téléphone


class Station(BaseModel):
    device_id: str = Field(max_length=80)  # identifiant de l'appareil Syncthing du PC
    name: str = Field(default="", max_length=60)
    replace: bool = False  # remplacer un autre PC déjà déclaré


def create_router(sync: SyncSettings) -> APIRouter:
    """Chaque changement est une `SyncRequest`, que le journal de l'instance montre (`overview.py`)."""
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

    @router.get("/api/sync/station")
    def station():
        """Le PC GalWin de l'instance (propriétaire) : connexion, ID du serveur, dossiers partagés."""
        return sync.station()

    @router.put("/api/sync/station")
    def set_station(body: Station, user: CurrentUser):
        run(lambda: sync.set_station(user, body.device_id, body.name, body.replace))
        return sync.station()

    @router.delete("/api/sync/station")
    def remove_station(user: CurrentUser):
        run(lambda: sync.remove_station(user))
        return sync.station()

    return router
