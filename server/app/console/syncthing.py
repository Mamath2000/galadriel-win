"""Écran « Syncthing » de la console (homelab#471) : adresse et clé de l'API (gardée dans le fichier de secrets
de la console, jamais renvoyée), test de connexion, et pour chaque instance : synchro activée, téléphones et dossiers en
nombre, dernière application, erreurs. Jamais un nom de fichier ; la console n'active ni ne valide rien pour un
utilisateur.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import func, select

from ..db.core import SyncDevice, SyncFolder, SyncInstance, SyncRequest, SyncRequestStatus, SyncState
from ..server_settings import valid_url
from ..sync.syncthing import KeyRefused, Rejected, SyncthingSettings, Unavailable
from ..sync.worker import Reconciler
from .hosting import Hosting
from .secret_file import SecretFile


class ConnectionBody(BaseModel):
    url: str = Field(max_length=300)  # "" efface la connexion, clé comprise
    # "" : garde celle qui est enregistrée. Elle part dans un en-tête HTTP : ASCII visible seulement.
    api_key: Annotated[str, StringConstraints(strip_whitespace=True, max_length=200, pattern=r"^[!-~]*$")] = ""


def create_syncthing_router(sync: Reconciler, hosting: Hosting, secrets: SecretFile) -> APIRouter:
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

    @router.put("/api/syncthing/settings")
    def set_connection(body: ConnectionBody, request: Request):
        before, url = sync.settings, body.url.strip().rstrip("/")
        if url:
            if not valid_url(url):
                raise HTTPException(422, "invalid_syncthing_url")
            # comme le mot de passe SMTP : la clé enregistrée ne part jamais vers une autre adresse
            api_key = body.api_key or (before.api_key if url == before.url else "")
            if not api_key:
                raise HTTPException(422, "syncthing_key_required")
            after = replace(before, url=url, api_key=api_key)
        else:
            after = SyncthingSettings()
        if after != before:
            secrets.put("syncthing", {"url": after.url, "api_key": after.api_key} if url else {})
            sync.configure(after)
            summary = f"Connexion à Syncthing modifiée ({url})" if url else "Connexion à Syncthing effacée"
            hosting.record(request.state.user.username, "settings_updated", None, summary)
        return overview()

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
