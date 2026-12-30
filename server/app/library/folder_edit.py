"""Écran « Modifier le dossier » (homelab#533), moteur local seulement : `/api/library/folder-edit*`.

L'écran prépare tout sans rien écrire, puis envoie l'ensemble en une fois. Contrôles d'abord, puis étapes : dossiers
créés, détection des personnes, métadonnées, suppressions (corbeille), déplacements,
ordre. La détection passe avant les déplacements : elle peut
retirer des noms des fichiers, et un fichier réécrit après son déplacement ne pourrait plus revenir en arrière.
Une étape en échec défait les précédentes. « Annuler » les défait toutes, dans l'ordre inverse.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .. import fsutil
from ..db.models import Folder, LibraryOp, Photo
from ..people.detection import folder_off, parent
from ..people.service import People, PeopleBusy
from ..video import is_video
from . import folder_meta, writer
from .api import TagRef, _photo_item
from .job import ScanJob
from .ops import LibraryOps, OpBusy, OpError, Planner, check_name
from .ops import Request as OpRequest

log = logging.getLogger("galadriel.folder_edit")

MAX = writer.MAX_PHOTOS
NAMES_TIMEOUT = 600  # secondes laissées à l'écriture des noms avant de déplacer des fichiers


class PhotoChange(BaseModel):
    """Changements d'une photo : champ absent = inchangé, `null` = effacé."""

    uid: str
    date: str | None = None
    place: str | None = Field(None, max_length=255)
    gps: tuple[float, float] | None = None
    add: list[TagRef] = []
    remove: list[TagRef] = []
    off: bool | None = Field(None, description="détection des personnes : coupée, activée")

    def change(self) -> writer.Change:
        given = self.model_fields_set
        return writer.Change(
            add=[(t.category, t.name) for t in self.add],
            remove=[(t.category, t.name) for t in self.remove],
            date=self.date if "date" in given else writer.UNSET,
            place=self.place if "place" in given else writer.UNSET,
            gps=self.gps if "gps" in given else writer.UNSET,
        )


class NewFolder(BaseModel):
    key: str = Field(pattern=r"^new-\d+$")
    name: str = Field(max_length=300)


class Placement(BaseModel):
    """`folder` : numéro d'un dossier, ou clé d'un dossier à créer. `uids` : photos à y ranger, ou son ordre entier."""

    folder: int | str
    uids: list[str] = Field(min_length=1, max_length=20_000)


class FolderDetection(BaseModel):
    folder: int | str
    off: bool


class Save(BaseModel):
    folder: int
    photos: list[PhotoChange] = Field([], max_length=MAX)
    new: list[NewFolder] = Field([], max_length=200)
    moves: list[Placement] = Field([], max_length=500)
    orders: list[Placement] = Field([], max_length=500)
    detection: list[FolderDetection] = Field([], max_length=500)
    forget: list[str] = Field([], max_length=20_000, description="photos coupées dont les noms sont retirés")
    delete: list[str] = Field([], max_length=20_000, description="photos à mettre à la corbeille")


class Question(BaseModel):
    uids: list[str] | None = Field(None, max_length=20_000)
    folder: int | None = None


class Undo(BaseModel):
    steps: list[str] = Field(min_length=1, max_length=MAX)


@dataclass
class _Checked:
    root: str  # chemin du dossier ouvert
    changes: list[tuple[writer.Change, list[int]]] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    ids: dict[str, int] = field(default_factory=dict)  # identifiant public -> identifiant de l'index
    rels: dict[int | str, str] = field(default_factory=dict)  # dossier -> chemin, dossiers à créer compris


def _photos(n: int) -> str:
    return f"{n} photo{'s' if n > 1 else ''}"


class FolderEdit:
    def __init__(self, ops: LibraryOps, people: People):
        self.ops, self.people = ops, people
        self.db, self.library = ops.db, ops.library

    # --- lecture ---

    def view(self, folder_id: int) -> dict:
        """Photos du dossier (sans ses sous-dossiers) dans l'ordre de leurs fichiers, tous ses sous-dossiers, et la
        détection des personnes de chacun."""
        with self.db.session() as s:
            f = s.get(Folder, folder_id)
            if f is None:
                raise LookupError("dossier introuvable")
            photos = list(
                s.scalars(
                    select(Photo)
                    .where(Photo.folder_id == f.id)
                    .options(selectinload(Photo.tags), selectinload(Photo.folder))
                    .order_by(Photo.rel_path)
                )
            )
            folders, inside = Planner(s, self.library).subtree(f.rel_path) if f.rel_path else ([f], photos)
            count: dict[int, int] = defaultdict(int)
            for p in inside:
                count[p.folder_id] += 1
            faces = self.people.detection.view(photos)
            own: dict[str, bool] = {}
            if not self.people.store.empty():
                with self.people.store.tx() as c:
                    own = self.people.detection.folders(c)

            def out(x: Folder) -> dict:
                return {
                    "id": x.id,
                    "name": x.name,
                    "path": x.rel_path[len(f.rel_path) :].lstrip("/"),
                    "count": count[x.id],
                    "off": folder_off(x.rel_path, own),
                    "own": own.get(x.rel_path),
                }

            return {
                **out(f),
                "rel_path": f.rel_path,
                "folders": [out(x) for x in folders if x.id != f.id],
                "photos": [
                    {
                        **_photo_item(p),
                        "size": p.size,
                        "lat": p.lat,
                        "lon": p.lon,
                        "tags": [{"name": t.name, "category": t.category.value} for t in p.tags],
                        "detection": faces[p.id],
                    }
                    for p in photos
                ],
            }

    def question(self, q: Question) -> dict:
        with self.db.session() as s:
            if q.folder is not None:
                f = s.get(Folder, q.folder)
                if f is None:
                    raise LookupError("dossier introuvable")
                out = self.people.detection.question(folder=f.rel_path)
            else:
                ids = list(s.scalars(select(Photo.id).where(Photo.uid.in_(q.uids or []))))
                out = self.people.detection.question(photo_ids=ids)
            uids = []
            for i in range(0, len(out["photos"]), 500):
                uids += s.scalars(select(Photo.uid).where(Photo.id.in_(out["photos"][i : i + 500])))
        return {"names": out["names"], "uids": uids}

    # --- contrôles ---

    def check(self, s: Session, b: Save) -> _Checked:
        f = s.get(Folder, b.folder)
        if f is None:
            raise OpError("dossier introuvable")
        out = _Checked(f.rel_path)
        problems = out.problems
        plan = Planner(s, self.library)
        folders = plan.subtree(f.rel_path)[0] if f.rel_path else [f]
        out.rels = {x.id: x.rel_path for x in folders}

        # dossiers à créer
        names: set[str] = set()
        for n in b.new:
            try:
                name = check_name(n.name)
                problems += plan.create_folder(f.id, name).errors
            except OpError as e:
                problems.append(str(e))
                continue
            if name.lower() in names or n.key in out.rels:
                problems.append(f"« {name} » : deux nouveaux sous-dossiers du même nom")
            names.add(name.lower())
            out.rels[n.key] = f"{f.rel_path}/{name}" if f.rel_path else name

        # photos citées
        cited = {p.uid for p in b.photos} | set(b.forget)
        cited |= {u for x in (*b.moves, *b.orders) for u in x.uids}
        gone = set(b.delete)
        if gone & cited:
            raise OpError("une photo à supprimer est aussi modifiée ou rangée : rouvrir l'écran")
        cited |= gone
        rows: dict[str, Photo] = {}
        wanted = list(cited)
        for i in range(0, len(wanted), 500):
            rows.update({p.uid: p for p in s.scalars(select(Photo).where(Photo.uid.in_(wanted[i : i + 500])))})
        if len(rows) != len(cited):
            raise OpError("une photo a été renommée ou supprimée entre-temps : rouvrir l'écran")
        out.ids = {uid: p.id for uid, p in rows.items()}
        known = set(out.rels)
        if any(x.folder not in known for x in (*b.moves, *b.orders, *b.detection)):
            raise OpError("sous-dossier introuvable : rouvrir l'écran")

        # métadonnées : les photos qui reçoivent la même chose sont écrites ensemble
        groups: dict[str, tuple[writer.Change, list[int]]] = {}
        for p in b.photos:
            try:
                change = p.change().normalized()
            except writer.WriteError as e:
                problems.append(str(e))
                continue
            if not change.empty():
                groups.setdefault(repr(change), (change, []))[1].append(out.ids[p.uid])
        out.changes = list(groups.values())
        aside = [rows[p.uid] for p in b.photos if "gps" in p.model_fields_set]
        beside = [t.src.name for t in writer.plan(self.library, aside) if t.sidecar is not None and not is_video(t.src)]
        if beside:
            more = f" et {len(beside) - 3} autres" if len(beside) > 3 else ""
            problems.append(f"position GPS impossible sur une photo avec XMP annexe : {', '.join(beside[:3])}{more}")

        # rangement
        where = {p.id: p.folder_id for p in rows.values()}
        moved: set[int] = set()
        for m in b.moves:
            ids = [out.ids[u] for u in m.uids]
            if moved & set(ids) or len(ids) != len(set(ids)):
                raise OpError("une photo est rangée à deux endroits : rouvrir l'écran")
            moved |= set(ids)
            if isinstance(m.folder, int):
                problems += plan.move_photos(m.uids, m.folder).errors
            else:
                stems = [Path(rows[u].rel_path).stem.lower() for u in m.uids]
                for stem in sorted({x for x in stems if stems.count(x) > 1}):
                    problems.append(f"deux photos « {stem} » iraient dans « {out.rels[m.folder]} »")
            where.update(dict.fromkeys(ids, m.folder))
        for o in b.orders:
            if not out.rels[o.folder]:
                problems.append("la racine de la bibliothèque ne se réordonne pas")
                continue
            here = {p.id for p in plan.direct_photos(out.rels[o.folder])} if isinstance(o.folder, int) else set()
            here = (here - moved - {out.ids[u] for u in gone}) | {pid for pid in moved if where[pid] == o.folder}
            if len(o.uids) != len(set(o.uids)) or {out.ids[u] for u in o.uids} != here:
                raise OpError("le contenu d'un dossier a changé entre-temps : rouvrir l'écran")
        out.problems = list(dict.fromkeys(problems))
        return out

    def preview(self, b: Save) -> dict:
        with self.db.session() as s:
            return {"problems": self.check(s, b).problems}

    # --- enregistrement ---

    def save(self, b: Save, user: str | None) -> dict:
        with self.db.session() as s:
            ok = self.check(s, b)
        if ok.problems:
            raise OpError(ok.problems[0])
        self.people.flush_names(NAMES_TIMEOUT)  # un visage nommé juste avant : son tag s'écrit encore
        steps: list[str] = []
        failed: list[dict] = []
        try:
            keys = self._create(b, ok, user, steps)
            self._detect(b, ok, user, steps)
            self._write(ok, user, steps, failed)
            self._place(b, ok, keys, user, steps)
        except Exception as e:
            log.exception("enregistrement du dossier « %s » interrompu", ok.root)
            left = self._back(steps, user)
            if left is None:
                raise OpError(f"rien n'a été modifié : {e}") from None
            raise OpError(f"{e} ; retour en arrière incomplet, voir l'historique : {left}") from None
        touched = {pid for _, ids in ok.changes for pid in ids} | {ok.ids[u] for m in b.moves for u in m.uids}
        touched |= {ok.ids[p.uid] for p in b.photos if p.off is not None}
        return {"steps": steps, "photos": len(touched), "deleted": len(set(b.delete)), "failed": failed}

    def _create(self, b: Save, ok: _Checked, user: str | None, steps: list[str]) -> dict[int | str, int]:
        """Crée les sous-dossiers ; rend le numéro de chaque dossier, nouveaux compris."""
        keys: dict[int | str, int] = {k: k for k in ok.rels if isinstance(k, int)}
        for n in b.new:
            op = self.ops.run(OpRequest("create_folder", parent=b.folder, name=n.name), user)
            steps.append(f"op:{op['id']}")
            with self.db.session() as s:
                keys[n.key] = s.scalar(select(Folder.id).where(Folder.rel_path == op["target"]))
        return keys

    def _detect(self, b: Save, ok: _Checked, user: str | None, steps: list[str]) -> None:
        where = {ok.ids[u]: ok.rels[m.folder] for m in b.moves for u in m.uids}
        chosen = {ok.ids[p.uid]: p.off for p in b.photos if p.off is not None}
        folders = {ok.rels[d.folder]: d.off for d in b.detection}
        if not chosen and not folders and not b.forget:
            return
        with self.db.session() as s:
            photos = {}
            for pid, off in chosen.items():
                photos[pid] = (off, where.get(pid, parent(s.get(Photo, pid).rel_path)))
        action = self.people.detection.save(folders, photos, [ok.ids[u] for u in b.forget], user)
        steps.append(f"people:{action}")
        self.people.flush_names(NAMES_TIMEOUT)

    def _write(self, ok: _Checked, user: str | None, steps: list[str], failed: list[dict]) -> None:
        labels = (("date", "la date"), ("place", "le lieu"), ("gps", "la position"))
        for change, ids in ok.changes:
            what = [text for k, text in labels if getattr(change, k) is not writer.UNSET]
            if change.add or change.remove:
                signs = [f"+{n}" for _, n in change.add] + [f"−{n}" for _, n in change.remove]
                what.append(f"tags {', '.join(signs)}")
            journal = self.ops.journal(user, f"{ok.root} : {', '.join(what)} sur {_photos(len(ids))}")
            result = writer.write(self.db, self.library, ids, change, journal=journal)
            if journal.op_id is not None:
                steps.append(f"op:{journal.op_id}")
            failed += result.failed

    def _place(self, b: Save, ok: _Checked, keys: dict, user: str | None, steps: list[str]) -> None:
        """Suppressions, déplacements puis ordre : les photos qui restent sont numérotées sans trou.
        Un déplacement change l'identifiant public d'une photo : relu à chaque étape."""

        def now(uids: list[str]) -> list[str]:
            ids = [ok.ids[u] for u in uids]
            with self.db.session() as s:
                found: dict[int, str] = {}
                for i in range(0, len(ids), 500):
                    q = select(Photo.id, Photo.uid).where(Photo.id.in_(ids[i : i + 500]))
                    found.update({pid: uid for pid, uid in s.execute(q)})
            return [found[pid] for pid in ids]

        if b.delete:
            op = self.ops.run(OpRequest("delete_photos", uids=now(list(dict.fromkeys(b.delete)))), user)
            steps.append(f"op:{op['id']}")
        for m in b.moves:
            op = self.ops.run(OpRequest("move_photos", into=keys[m.folder], uids=now(m.uids)), user)
            steps.append(f"op:{op['id']}")
        for o in b.orders:
            req = OpRequest("reorder", folder=keys[o.folder], uids=now(o.uids))
            with self.db.session() as s:
                if self.ops.plan(s, req).same:
                    continue
            steps.append(f"op:{self.ops.run(req, user)['id']}")
        if b.moves and not self.people.store.empty():
            with self.people.store.tx() as c:  # photos passées dans un dossier réglé autrement
                self.people._reconcile(c)

    # --- annulation ---

    def _back(self, steps: list[str], user: str | None) -> str | None:
        """Défait ces étapes, la dernière d'abord ; rend ce qui a empêché de finir, None si tout est défait."""
        for step in reversed(steps):
            kind, _, number = step.partition(":")
            try:
                if kind == "people":
                    self.people.undo(user, action=int(number))
                    self.people.flush_names(NAMES_TIMEOUT)
                else:
                    self._forget_identity(int(number))
                    self.ops.undo(int(number), user)
            except Exception as e:  # noqa: BLE001 - rapporté à l'écran
                log.warning("annulation arrêtée à l'étape %s : %s", step, e)
                return str(e)
        return None

    def undo(self, steps: list[str], user: str | None) -> dict:
        problem = self._back(steps, user)
        if problem is not None:
            raise OpError(f"annulation incomplète, voir l'historique : {problem}")
        return {"undone": len(steps)}

    def _forget_identity(self, op_id: int) -> None:
        """Un dossier créé par l'enregistrement a pu recevoir son `.galadriel.json` : seul, il n'empêche pas de retirer
        le dossier. Il ne contient que l'identité d'un dossier qui disparaît."""
        with self.db.session() as s:
            op = s.get(LibraryOp, op_id)
            made = [it.dst for it in op.items if it.kind == "mkdir"] if op and op.kind == "create_folder" else []
        for rel in made:
            path = self.library / rel
            if path.is_dir() and [x.name for x in path.iterdir()] == [folder_meta.META]:
                fsutil.unlink(path / folder_meta.META)


def create_router(edit: FolderEdit, scan_job: ScanJob | None = None) -> APIRouter:
    r = APIRouter(prefix="/api/library/folder-edit", tags=["bibliothèque"])

    def _call(fn: Callable[[], Any], writes: bool = False):
        if writes and scan_job is not None and scan_job.running:
            raise HTTPException(409, "un scan est en cours")
        job = edit.people.job  # des fichiers déplacés pendant qu'on les analyse seraient comptés illisibles
        if writes and job.running and not job.atelier:
            raise HTTPException(409, "une analyse des personnes est en cours : attendre sa fin, ou l'arrêter")
        try:
            return fn()
        except LookupError as e:
            raise HTTPException(404, str(e)) from None
        except (OpBusy, PeopleBusy) as e:
            raise HTTPException(409, str(e)) from None
        except (OpError, writer.WriteError) as e:
            raise HTTPException(422, str(e)) from None

    def _user(request: Request) -> str | None:
        user = getattr(request.state, "user", None)
        return user.username if user else None

    @r.get("/{folder_id}")
    def view(folder_id: int):
        """Tout ce que l'écran montre d'un dossier : ses photos (sans les sous-dossiers) et ses sous-dossiers."""
        return _call(lambda: edit.view(folder_id))

    @r.post("/names/preview")
    def names(q: Question):
        """Personnes identifiées sur les photos dont on s'apprête à couper la détection. Rien n'est modifié."""
        return _call(lambda: edit.question(q))

    @r.post("/preview")
    def preview(b: Save):
        """Ce qui empêcherait d'enregistrer. Rien n'est modifié."""
        return _call(lambda: edit.preview(b))

    @r.post("")
    def save(b: Save, request: Request):
        """Enregistre tout ; `steps` sert à tout annuler."""
        return _call(lambda: edit.save(b, _user(request)), writes=True)

    @r.post("/undo")
    def undo(b: Undo, request: Request):
        """Défait un enregistrement (`steps` tel que rendu)."""
        return _call(lambda: edit.undo(b.steps, _user(request)), writes=True)

    return r
