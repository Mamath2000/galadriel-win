"""API des personnes : `/api/people*` (opérateur, moteur local de GalWin seulement, voir auth/policy.py)."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from ..db import Database
from ..db.models import Folder, Photo
from ..library.api import in_folder
from .service import People, PeopleBusy, PeopleError

MAX = 20_000


class Target(BaseModel):
    """Un dossier (sous-dossiers compris) ou des photos."""

    folder: int | None = None
    uids: list[str] | None = Field(default=None, min_length=1, max_length=MAX)


class Action(BaseModel):
    """`attach` : ces groupes ou visages sont cette personne (`person`, ou `name`) ; `detach` : ces groupes ne sont pas
    leur personne ; `split` : ces visages sortent de leur groupe ; `exclude` / `restore` ; `rename` une personne.
    Depuis Retoucher : `name`, comme `attach`, pour un visage nommé sur sa photo ; `confirm` : noms proposés acceptés
    tels qu'affichés (`pairs` : visage, personne)."""

    kind: Literal["attach", "detach", "split", "exclude", "restore", "rename", "name", "confirm"]
    groups: list[int] = Field(default=[], max_length=MAX)
    faces: list[int] = Field(default=[], max_length=MAX)
    pairs: list[tuple[int, int]] = Field(default=[], max_length=1000)
    person: int | None = None
    name: str | None = Field(default=None, max_length=300)


def create_router(people: People, db: Database) -> APIRouter:
    r = APIRouter(prefix="/api/people", tags=["personnes"])

    def _user(request: Request) -> str | None:
        user = getattr(request.state, "user", None)
        return user.username if user else None

    def _call(fn):
        try:
            return fn()
        except PeopleBusy as e:
            raise HTTPException(409, str(e)) from None
        except PeopleError as e:
            raise HTTPException(422, str(e)) from None
        except LookupError as e:
            raise HTTPException(404, str(e)) from None

    @r.get("")
    def overview():
        """Personnes, comptes de ce qui attend un nom, analyse et écriture des noms en cours."""
        return people.overview()

    @r.get("/job")
    def job():
        """Analyse en cours ou dernière faite."""
        return people.job.as_dict()

    def _photo(uid: str):
        try:
            return people.atelier.atelier.find(uid)
        except (FileNotFoundError, ValueError):
            raise HTTPException(404, "photo introuvable") from None

    @r.get("/atelier/{uid}")
    def atelier_photo(uid: str):
        """Visages d'une photo de l'atelier, cadres dans le repère de l'original ; pas encore analysée : elle
        passe devant."""
        return people.atelier.look(_photo(uid))

    @r.post("/atelier/{uid}/detect")
    def atelier_detect(uid: str):
        """Cherche (ou cherche de nouveau) les visages de cette photo, même si son groupe n'est pas identifié."""
        return people.atelier.detect(_photo(uid))

    @r.get("/photos/{uid}")
    def photo(uid: str, among: Annotated[list[int] | None, Query(max_length=1000)] = None):
        """Visages d'une photo de la bibliothèque, cadres dans le repère de l'image affichée. Ne lance aucune analyse :
        `status` `new` si elle n'en a pas eu. `among` : personnes (celles du dossier) à proposer d'abord aux visages
        sans nom sûr ; rien n'est enregistré."""
        with db.session() as s:
            row = s.execute(
                select(Photo.id, Photo.rel_path, Photo.size, Photo.mtime_ns).where(Photo.uid == uid)
            ).one_or_none()
        if row is None:
            raise HTTPException(404, "photo introuvable")
        return people.look(row, among or ())

    @r.get("/persons/{person_id}")
    def person(person_id: int):
        """Une personne et ses groupes de détection."""
        return _call(lambda: people.person(person_id))

    @r.get("/groups")
    def groups(lone: bool = False):
        """Groupes sans personne : de plusieurs visages, ou (`lone`) d'un seul."""
        return people.loose(lone)

    @r.get("/review")
    def review(folder: int | None = None):
        """Groupes à confirmer et groupes sans personne, isolés compris : de toute la bibliothèque, ou ceux qui ont un
        visage dans ce dossier (sous-dossiers compris)."""
        uids = None
        if folder is not None:
            with db.session() as s:
                cond = in_folder(s, folder)
                if cond is not None:
                    uids = set(s.scalars(select(Photo.uid).where(cond)))
        return people.review(uids)

    @r.get("/groups/{group_id}/cut")
    def cut(group_id: int):
        """Coupure proposée d'un groupe en deux : visages du nouveau groupe. Rien n'est modifié."""
        return {"faces": _call(lambda: people.cut(group_id))}

    @r.get("/excluded")
    def excluded():
        """Visages exclus, le dernier d'abord."""
        return people.excluded()

    @r.get("/faces/{face_id}/image")
    def image(face_id: int):
        path = _call(lambda: people.image(face_id))
        # Vary : le même numéro désigne un autre visage dans une autre instance
        headers = {"Cache-Control": "private, no-cache", "Vary": "Cookie"}
        return FileResponse(path, media_type="image/jpeg", headers=headers)

    @r.post("/analyze", status_code=202)
    def analyze(target: Target):
        """Cherche les visages d'un dossier ou de photos, en tâche de fond. Aucune photo n'est modifiée."""
        if (target.uids is None) == (target.folder is None):
            raise HTTPException(422, "donner soit des photos (uids), soit un dossier (folder)")
        with db.session() as s:
            if target.folder is not None:
                folder = s.get(Folder, target.folder)
                if folder is None:
                    raise HTTPException(404, "dossier introuvable")
                cond = in_folder(s, folder.id)
                ids = list(s.scalars(select(Photo.id).where(*([cond] if cond is not None else []))))
                label = folder.name or "Bibliothèque"
            else:
                ids = list(s.scalars(select(Photo.id).where(Photo.uid.in_(target.uids))))
                if len(ids) != len(set(target.uids)):
                    raise HTTPException(404, "photo introuvable")
                label = f"{len(ids)} photo{'s' if len(ids) > 1 else ''}"
        if not ids:
            raise HTTPException(422, "aucune photo dans ce dossier")
        _call(lambda: people.analyze(ids, label))
        return people.job.as_dict()

    @r.post("/stop")
    def stop():
        """Arrête l'analyse en cours ; ce qui est fait est gardé."""
        people.stop()
        return people.job.as_dict()

    @r.post("/actions")
    def act(a: Action, request: Request):
        """Une décision de l'utilisateur, annulable. Les noms sont ensuite écrits dans les photos en tâche de fond."""
        user = _user(request)
        if a.kind == "rename":
            if a.person is None or not a.name:
                raise HTTPException(422, "donner la personne et son nouveau nom")
            return _call(lambda: people.rename(a.person, a.name, user))
        if a.kind == "confirm":
            return _call(lambda: people.confirm(a.pairs, user))
        if not a.groups and not a.faces:
            raise HTTPException(422, "rien de choisi")
        if a.kind in ("attach", "name"):
            if (a.person is None) == (not a.name):
                raise HTTPException(422, "donner une personne ou un nom")
            return _call(lambda: people.attach(a.groups, a.faces, a.person, a.name, user, lone=a.kind == "name"))
        if a.kind == "exclude":
            return _call(lambda: people.exclude(a.groups, a.faces, user))
        if a.kind == "detach":
            return _call(lambda: people.detach(a.groups, user))
        return _call(lambda: (people.split if a.kind == "split" else people.restore)(a.faces, user))

    @r.post("/undo")
    def undo(request: Request):
        """Défait la dernière action, noms écrits compris."""
        return _call(lambda: people.undo(_user(request)))

    return r
