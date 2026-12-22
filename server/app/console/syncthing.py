"""Écran « Syncthing » de la console (homelab#471) : réglages en lecture seule (ils viennent de `syncthing.env`), test
de connexion, et pour chaque instance : synchro activée, téléphones et dossiers en nombre, dernière application,
erreurs. Jamais un nom de fichier ; la console n'active ni ne valide rien pour un utilisateur.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from sqlalchemy import func, select

from ..db.core import SyncDevice, SyncFolder, SyncInstance, SyncRequest, SyncRequestStatus, SyncState
from ..sync.syncthing import KeyRefused, Rejected, Unavailable
from ..sync.worker import Reconciler


def create_syncthing_router(sync: Reconciler) -> APIRouter:
    router = APIRouter()

    @router.get("/api/syncthing")
    def overview():
        core = sync.core
        with core.session() as s:
            state = s.get(SyncState, 1)
            devices = dict(
                s.execute(select(SyncDevice.instance_id, func.count()).group_by(SyncDevice.instance_id)).all()
            )
            folders = dict(
                s.execute(select(SyncFolder.instance_id, func.count()).group_by(SyncFolder.instance_id)).all()
            )
            pending = dict(
                s.execute(
                    select(SyncRequest.instance_id, func.count())
                    .where(SyncRequest.status == SyncRequestStatus.PENDING)
                    .group_by(SyncRequest.instance_id)
                ).all()
            )
            rows = list(s.scalars(select(SyncInstance).order_by(SyncInstance.instance_id)))
            return {
                "settings": sync.settings.public(),
                "configured": sync.settings.configured,
                "server_device_id": state.server_device_id if state else None,
                "version": state.version if state else None,
                "checked_at": state.checked_at if state else None,
                "error": sync.last_error or (state.error if state else None),
                "paused_until": sync.paused_until,
                "instances": [
                    {
                        "id": r.instance_id,
                        "enabled": r.enabled,
                        "devices": devices.get(r.instance_id, 0),
                        "folders": folders.get(r.instance_id, 0),
                        "pending": pending.get(r.instance_id, 0),
                        "applied_at": r.applied_at,
                        "error": r.error,
                    }
                    for r in rows
                ],
            }

    @router.post("/api/syncthing/test")
    def test():
        """Joint Syncthing maintenant, puis repasse sur toutes les instances."""
        try:
            info = sync.check()
            sync.run_once(full=True)
        except (Unavailable, KeyRefused, Rejected) as e:
            raise HTTPException(502, str(e)) from None
        sync.paused_until, sync.last_error = None, None
        return info

    return router
