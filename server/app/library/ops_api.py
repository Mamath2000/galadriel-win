"""API des opérations sur les fichiers de la bibliothèque : `/api/library/ops*`, et de sa corbeille :
`/api/library/trash*` (voir auth/policy.py).

Toujours en deux temps dans l'interface : `preview` (ce qui sera fait, collisions, rien n'est modifié), puis
l'exécution.
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..db.models import Folder, Photo
from . import thumbs
from .api import _file
from .ops import LibraryOps, OpBusy, OpError
from .ops import Request as OpRequest


class OpBody(BaseModel):
    kind: Literal[
        "create_folder",
        "rename_folder",
        "move_folder",
        "merge_folders",
        "delete_folder",
        "delete_photos",
        "move_photos",
        "reorder",
    ]
    folder: int | None = None
    parent: int | None = None
    into: int | None = None
    name: str | None = Field(default=None, max_length=300)
    uids: list[str] | None = Field(default=None, max_length=20_000)

    def request(self) -> OpRequest:
        return OpRequest(self.kind, self.folder, self.parent, self.into, self.name, self.uids)


class EmptyBody(BaseModel):
    """Les entrées affichées : ce qui est arrivé dans la corbeille depuis n'est pas vidé avec."""

    ids: list[int] = Field(max_length=100_000)


def _call(fn):
    try:
        return fn()
    except OpBusy as e:
        raise HTTPException(409, str(e)) from None
    except OpError as e:
        raise HTTPException(422, str(e)) from None


def create_trash_router(ops: LibraryOps) -> APIRouter:
    r = APIRouter(prefix="/api/library/trash", tags=["bibliothèque"])

    @r.get("")
    def content():
        """Ce que la corbeille contient, le plus récent d'abord. Restaurer : `POST /api/library/ops/{id}/undo`."""
        return ops.trash.entries()

    @r.get("/{op_id}/{uid}/thumb/{size}")
    def thumb(op_id: int, uid: str, size: int, request: Request):
        path = ops.trash.thumb(op_id, uid, size) if size in thumbs.SIZES else None
        if path is None:
            raise HTTPException(404, "miniature absente")
        return _file(path, request, "image/webp")

    @r.post("/empty")
    def empty(body: EmptyBody):
        """Supprime pour de bon ces entrées : elles ne se restaurent plus."""
        return _call(lambda: ops.empty_trash(body.ids))

    return r


def create_router(ops: LibraryOps) -> APIRouter:
    r = APIRouter(prefix="/api/library/ops", tags=["bibliothèque"])

    def _user(request: Request) -> str | None:
        user = getattr(request.state, "user", None)
        return user.username if user else None

    @r.post("/preview")
    def preview(body: OpBody):
        """Ce que l'opération ferait : fichiers et photos touchés, renommages, collisions. Rien n'est modifié."""
        return _call(lambda: ops.preview(body.request()))

    @r.post("")
    def run(body: OpBody, request: Request):
        """Exécute l'opération (refusée s'il y a la moindre collision), journalisée et annulable."""
        op = _call(lambda: ops.run(body.request(), _user(request)))
        if op.get("target") is not None:
            with ops.db.session() as s:
                op["target_id"] = s.scalar(select(Folder.id).where(Folder.rel_path == op["target"]))
        return op

    @r.get("")
    def history(
        folder: int | None = Query(None, description="opérations qui ont touché ce dossier"),
        photo: str | None = Query(None, description="opérations qui ont touché cette photo (uid)"),
        limit: int = Query(100, ge=1, le=500),
    ):
        """Journal des opérations, la plus récente d'abord."""
        ops.maybe_purge()
        with ops.db.session() as s:
            folder_rel = photo_rel = None
            if folder is not None:
                f = s.get(Folder, folder)
                if f is None:
                    raise HTTPException(404, "dossier introuvable")
                folder_rel = f.rel_path
            if photo is not None:
                photo_rel = s.scalar(select(Photo.rel_path).where(Photo.uid == photo))
                if photo_rel is None:
                    raise HTTPException(404, "photo introuvable")
        return ops.history(folder=folder_rel, photo=photo_rel, limit=limit)

    @r.post("/{op_id}/undo/preview")
    def undo_preview(op_id: int):
        """Peut-on annuler ? Sinon, pourquoi (fichier modifié depuis, corbeille vidée, déjà annulée…)."""
        return _call(lambda: ops.undo_preview(op_id))

    @r.post("/{op_id}/undo")
    def undo(op_id: int, request: Request):
        """Annule l'opération (restaure depuis la corbeille pour une suppression)."""
        return _call(lambda: ops.undo(op_id, _user(request)))

    return r
