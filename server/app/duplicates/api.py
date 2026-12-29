"""API des doublons : `/api/duplicates*` (opérateur, moteur local de GalWin seulement, voir auth/policy.py)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from .service import THRESHOLD, Duplicates


class RefuseBody(BaseModel):
    uids: Annotated[list[str], Field(min_length=2, max_length=2)]
    refused: bool = True  # False : la paire redevient un doublon possible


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

    @r.get("/pairs")
    def pairs(limit: int = Query(50, ge=1, le=2000), min_score: float = Query(THRESHOLD, ge=0, le=1)):
        """Doublons possibles de la bibliothèque. En supprimer un : `POST /api/library/ops` (corbeille, annulable)."""
        return {"job": duplicates.status(), **duplicates.pairs(limit, min_score)}

    @r.post("/refuse")
    def refuse(body: RefuseBody):
        """« Pas un doublon » : cette paire n'est plus proposée, même si les photos sont renommées ou taguées."""
        try:
            duplicates.refuse(body.uids, body.refused)
        except KeyError:
            raise HTTPException(404, "photo introuvable, ou pas encore analysée") from None
        return {"refused": body.refused}

    @r.post("/stop")
    def stop():
        """Arrête le calcul ; il reprendra au prochain scan ou au prochain lancement."""
        duplicates.stop()
        return duplicates.status()

    return r
