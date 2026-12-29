"""API des doublons : `/api/duplicates*` (opérateur, moteur local de GalWin seulement, voir auth/policy.py)."""

from __future__ import annotations

from fastapi import APIRouter

from .service import Duplicates


def create_router(duplicates: Duplicates) -> APIRouter:
    r = APIRouter(prefix="/api/duplicates", tags=["doublons"])

    @r.get("/job")
    def job():
        """Calcul des empreintes, en cours ou dernier fait."""
        return duplicates.status()

    @r.get("/atelier")
    def atelier():
        """Photos de l'atelier peut-être déjà dans la bibliothèque. Un simple avertissement : rien n'est bloqué."""
        return {"job": duplicates.status(), "matches": duplicates.matches()}

    @r.post("/stop")
    def stop():
        """Arrête le calcul ; il reprendra au prochain scan ou au prochain lancement."""
        duplicates.stop()
        return duplicates.status()

    return r
