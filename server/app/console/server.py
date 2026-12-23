"""Écran « Réglages » de la console : ce qui se règle sans toucher aux fichiers du serveur (`server_settings.py`)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import server_settings
from ..mail.sender import Mailer
from ..server_settings import MAX_SCANS, Values
from .hosting import Hosting


class SettingsBody(BaseModel):
    public_url: str = Field(max_length=300)  # "" : revient à celle de l'environnement
    max_scans: int = Field(ge=1, le=MAX_SCANS)


def create_settings_router(hosting: Hosting, mailer: Mailer) -> APIRouter:
    router = APIRouter()

    def dto() -> dict:
        values = server_settings.read(hosting.core)
        return {
            "public_url": values.public_url,
            "default_public_url": mailer.default_url,  # GALADRIEL_PUBLIC_URL, valable tant que rien n'est réglé ici
            "max_scans": values.max_scans,
            "max_scans_limit": MAX_SCANS,
        }

    @router.get("/api/settings")
    def settings():
        return dto()

    @router.put("/api/settings")
    def update(body: SettingsBody, request: Request):
        url = body.public_url.strip().rstrip("/")
        if url and not server_settings.valid_url(url):
            raise HTTPException(422, "invalid_public_url")
        before, after = server_settings.read(hosting.core), Values(url, body.max_scans)
        if after != before:
            server_settings.write(hosting.core, after)
            mailer.use_public_url(url)
            changed = []
            if after.public_url != before.public_url:
                changed.append(f"adresse publique : {url or 'celle de l’environnement'}")
            if after.max_scans != before.max_scans:
                changed.append(f"scans simultanés : {after.max_scans}")
            hosting.record(request.state.user.username, "settings_updated", None, "Réglages, " + ", ".join(changed))
        return dto()

    return router
