"""Opérations sur les fichiers de la bibliothèque : dossiers (homelab#421), ordre des photos (#422), journal,
corbeille et annulation (#423).

Garanties :

- **jamais d'écrasement** : un fichier est déplacé par lien dur puis suppression (le lien échoue si la cible existe) ;
  un dossier par renommage, après vérification que la cible n'existe pas. Un seul écrivain à la fois
  (`writer.write_lock`, partagé avec le scan, les écritures de métadonnées et l'exécution du plan de l'atelier) ;
- **journal d'intention** : chaque pas est enregistré (`LibraryOpItem`) *avant* d'être fait. Une erreur ramène les
  fichiers à l'état précédent ; une opération interrompue (arrêt brutal) est défaite au démarrage suivant (`recover`) ;
- **index mis à jour sur place**, dans la même transaction que le passage de l'opération à « faite » : l'identifiant
  d'une photo suit son chemin (hash), ses miniatures sont renommées, ses favoris restent. Tags, dates et lieux sont dans
  les fichiers : ils voyagent avec eux ;
- **corbeille** : une suppression déplace les fichiers dans `<bibliothèque>/.galadriel/corbeille/<jeton>/<chemin>`
  (même système de fichiers : déplacement instantané ; dossier caché : ignoré par le scan). Restaurer = annuler
  l'opération. Dans GalWin, seul le propriétaire la vide (`empty_trash`, `library/trash.py`) ; `trash_days` jours,
  s'il est donné, la vide tout seul ;
- **annulation** tant que les fichiers concernés n'ont pas changé depuis (taille et date de modification vérifiées),
  sinon refusée avec la liste des problèmes. Une annulation ne s'annule pas.

Nommage (convention de l'atelier) : les photos d'un dossier s'appellent `<nom du dossier> - 001.jpg`. Renommer le
dossier renomme celles qui suivent la convention ; les déplacer ou fusionner les renumérote après le plus grand numéro
du dossier d'arrivée ; réordonner les renumérote toutes. Un RAW, un XMP annexe ou une vidéo du même nom suivent leur
photo.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

from sqlalchemy import delete, exists, or_, select
from sqlalchemy.orm import Session, aliased

from .. import fsutil
from ..db import Database
from ..db.models import AlbumTag, Favorite, Folder, LibraryOp, LibraryOpItem, OpStatus, Photo, PhotoTag, Tag
from ..images import IMAGE_EXTS, RAW_EXTS
from ..service import photo_id
from ..video import VIDEO_EXTS
from . import folder_meta, history, thumbs
from . import writer as writer_mod
from .exiftool import ExifTool
from .scanner import photo_search_text
from .trash import DELETES, MISSING, TRASH, Trash, new_token
from .writer import Change, Target, WriteResult, touched_tags, write_lock

log = logging.getLogger("galadriel.ops")

META = folder_meta.META
# Fichiers qui accompagnent une photo sous le même nom : `x.dng`, `x.xmp`, `x.jpg.xmp`, `x.mov` (photo animée), `x.aae`.
_COMPANION = {e.lstrip(".") for e in IMAGE_EXTS | RAW_EXTS | VIDEO_EXTS} | {"xmp", "aae", "thm"}
_FORBIDDEN = re.compile(r'[\x00-\x1f<>:"/\\|?*]')
MAX_PHOTOS = 20_000
PREVIEW_SAMPLE = 50


class OpError(ValueError):
    """Demande impossible (nom invalide, collision, cible absente…) : rien n'a été modifié."""


class OpBusy(RuntimeError):
    """Un scan, une écriture ou une autre opération est en cours."""


def now() -> datetime:
    return datetime.now().replace(microsecond=0)


def check_name(name: str) -> str:
    """Nom de dossier valide sur Linux, en partage SMB et dans Nextcloud."""
    name = " ".join((name or "").split())
    if not name or len(name) > 200 or name.startswith(".") or name.endswith(".") or _FORBIDDEN.search(name):
        raise OpError('nom invalide : 1 à 200 caractères, sans « / \\ : * ? " < > | », sans point au début ni à la fin')
    return name


def _depth(rel: str) -> int:
    return 0 if not rel else rel.count("/") + 1


def _join(*parts: str) -> str:
    return "/".join(p for p in parts if p)


def _parent(rel: str) -> str:
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


def _base(rel: str) -> str:
    return rel.rsplit("/", 1)[-1]


def _within(rel: str, prefix: str) -> bool:
    return not prefix or rel == prefix or rel.startswith(prefix + "/")


def _rebase(rel: str, old: str, new: str) -> str:
    return new + rel[len(old) :] if old else _join(new, rel)


# --- plan ---------------------------------------------------------------------------------------------------------


@dataclass
class Step:
    kind: str  # file | dir | mkdir | rmdir
    src: str | None
    dst: str


@dataclass
class Plan:
    """Ce qu'une opération fera : pas sur les fichiers, changements de l'index, et ce qui l'empêche."""

    kind: str
    summary: str
    steps: list[Step] = field(default_factory=list)
    # Index : `folders` [ancien, nouveau] ; `photos` [ancien, nouveau, RAW ancien, RAW nouveau] ; `created` / `removed`
    # dossiers créés / retirés ; `deleted` photos et dossiers mis à la corbeille, avec les favoris à rétablir.
    index: dict = field(default_factory=lambda: {"folders": [], "photos": [], "created": [], "removed": []})
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # pour l'interface : dossier à afficher après l'opération
    target: str | None = None
    same: bool = False  # ordre demandé : déjà celui du dossier

    def error(self, msg: str) -> None:
        if msg not in self.errors:
            self.errors.append(msg)

    def preview(self) -> dict:
        photos = self.index["photos"]
        renamed = [(o, n) for o, n, *_ in photos if _base(o) != _base(n)]
        deleted = self.index.get("deleted", {})
        return {
            "kind": self.kind,
            "summary": self.summary,
            "ok": not self.errors,
            "errors": self.errors,
            "warnings": self.warnings,
            "files": sum(1 for st in self.steps if st.kind == "file" and ".galadriel-ordre-" not in (st.src or "")),
            "folders": len(self.index["folders"]) + len(self.index["created"]),
            "photos": len(photos) + len(deleted.get("photos", [])),
            "renamed": len(renamed),
            "sample": [{"from": o, "to": n} for o, n in (renamed or [(o, n) for o, n, *_ in photos])[:PREVIEW_SAMPLE]],
            "deleted": len(deleted.get("photos", [])),
            "target": self.target,
        }


class _Dir:
    """Contenu d'un dossier : noms présents (sans tenir compte de la casse) et fichiers de chaque photo."""

    def __init__(self, root: Path, rel: str, photos: list[Photo]):
        self.rel = rel
        self.path = root / rel if rel else root
        try:
            entries = list(os.scandir(self.path))
        except FileNotFoundError:
            raise OpError(f"dossier absent de la bibliothèque : {rel or '/'} (relancer un scan)") from None
        self.files = sorted(e.name for e in entries if e.is_file(follow_symlinks=False))
        self.dirs = sorted(e.name for e in entries if e.is_dir(follow_symlinks=False))
        self.taken = {n.lower() for n in self.files + self.dirs}
        stems = sorted({_stem_of(p): p for p in photos}.items(), key=lambda kv: -len(kv[0]))
        self.units: dict[int, list[str]] = {p.id: [] for p in photos}
        self.stem: dict[int, str] = {p.id: Path(p.rel_path).stem for p in photos}
        for name in self.files:
            low = name.lower()
            for stem, p in stems:
                if _companion(low, stem):
                    self.units[p.id].append(name)
                    break
        for p in photos:
            if Path(p.rel_path).name not in self.units[p.id]:
                raise OpError(f"fichier absent de la bibliothèque : {p.rel_path} (relancer un scan)")
        # `.galadriel.json` (identité et favoris du dossier, homelab#509) reste au dossier, jamais déplacé avec le
        # reste : une fusion le met à la corbeille
        self.loose = [n for n in self.files if n != META and not any(n in u for u in self.units.values())]
        self.meta = META in self.files


def _photos(n: int) -> str:
    return f"{n} photo{'s' if n > 1 else ''}"


def _stem_of(p: Photo) -> str:
    return Path(p.rel_path).stem.lower()


def _companion(low: str, stem: str) -> bool:
    if not low.startswith(stem + "."):
        return False
    rest = low[len(stem) + 1 :].split(".")
    return (len(rest) == 1 and rest[0] in _COMPANION) or (len(rest) == 2 and rest[0] in _COMPANION and rest[1] == "xmp")


def _renamed(name: str, old_stem: str, new_stem: str) -> str:
    return new_stem + name[len(old_stem) :]


_RANK = re.compile(r"^(?P<label>.+) - (?P<n>\d+)$")


def _convention(stem: str, folder_name: str) -> bool:
    """Nom de la forme `<nom du dossier> - 001`."""
    m = _RANK.match(stem)
    return bool(m and m.group("label") == folder_name)


def _next_rank(d: _Dir, folder_name: str) -> int:
    pattern = re.compile(rf"^{re.escape(folder_name)} - (\d+)\.[^.]+", re.IGNORECASE)
    return max((int(m.group(1)) for n in d.files if (m := pattern.match(n))), default=0) + 1


class Planner:
    def __init__(self, s: Session, root: Path):
        self.s = s
        self.root = root
        self._dirs: dict[str, _Dir] = {}

    # --- accès ---

    def folder(self, folder_id: int) -> Folder:
        f = self.s.get(Folder, folder_id)
        if f is None:
            raise OpError("dossier introuvable")
        return f

    def not_root(self, f: Folder) -> None:
        if not f.rel_path:
            raise OpError("la racine de la bibliothèque ne peut pas être modifiée ainsi")

    def direct_photos(self, rel: str) -> list[Photo]:
        fid = self.s.scalar(select(Folder.id).where(Folder.rel_path == rel))
        return list(self.s.scalars(select(Photo).where(Photo.folder_id == fid).order_by(Photo.rel_path))) if fid else []

    def dir(self, rel: str) -> _Dir:
        if rel not in self._dirs:
            self._dirs[rel] = _Dir(self.root, rel, self.direct_photos(rel))
        return self._dirs[rel]

    def subtree(self, rel: str) -> tuple[list[Folder], list[Photo]]:
        """Dossier, ses sous-dossiers et toutes leurs photos (index)."""
        like = rel.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"
        folders = list(
            self.s.scalars(
                select(Folder)
                .where((Folder.rel_path == rel) | Folder.rel_path.like(like, escape="\\"))
                .order_by(Folder.rel_path)
            )
        )
        ids = [f.id for f in folders]
        photos = list(self.s.scalars(select(Photo).where(Photo.folder_id.in_(ids)).order_by(Photo.rel_path)))
        return folders, photos

    def photos_by_uid(self, uids: list[str]) -> list[Photo]:
        if not uids:
            raise OpError("aucune photo choisie")
        if len(uids) > MAX_PHOTOS:
            raise OpError(f"au plus {MAX_PHOTOS} photos à la fois")
        photos = list(self.s.scalars(select(Photo).where(Photo.uid.in_(set(uids)))))
        if len(photos) != len(set(uids)):
            raise OpError("photo introuvable (relancer un scan ?)")
        return photos

    # --- aides ---

    def _move_dir_index(self, plan: Plan, old: str, new: str) -> None:
        folders, photos = self.subtree(old)
        for f in folders:
            plan.index["folders"].append([f.rel_path, _rebase(f.rel_path, old, new)])
        for p in photos:
            plan.index["photos"].append(
                [
                    p.rel_path,
                    _rebase(p.rel_path, old, new),
                    p.raw_path,
                    _rebase(p.raw_path, old, new) if p.raw_path else None,
                ]
            )

    def _unit_moves(
        self, plan: Plan, src: _Dir, p: Photo, dst_rel: str, new_stem: str, *, index_from: str | None = None
    ) -> None:
        """Pas et index pour déplacer / renommer une photo et ses fichiers. `index_from` : chemin de la photo dans
        l'index s'il diffère de son chemin sur disque au moment du pas (renommage après celui du dossier)."""
        old_stem = src.stem[p.id]
        for name in src.units[p.id]:
            plan.steps.append(Step("file", _join(src.rel, name), _join(dst_rel, _renamed(name, old_stem, new_stem))))
        old_rel = index_from or p.rel_path
        new_rel = _join(dst_rel, _renamed(Path(p.rel_path).name, old_stem, new_stem))
        new_raw = _join(dst_rel, _renamed(_base(p.raw_path), old_stem, new_stem)) if p.raw_path else None
        old_raw = (
            _join(_parent(old_rel), _base(p.raw_path)) if (p.raw_path and index_from) else p.raw_path
        )  # RAW à côté de la photo
        plan.index["photos"].append([old_rel, new_rel, old_raw, new_raw])

    def _check_free(self, plan: Plan, d: _Dir, names: list[str], planned: set[str]) -> None:
        for n in names:
            low = n.lower()
            if low in d.taken or low in planned:
                plan.error(f"« {n} » existe déjà dans {d.rel or 'la racine'}")
            planned.add(low)

    def _arrivals(self, plan: Plan, units: list[tuple[_Dir, Photo, str]], target: Folder) -> None:
        """Photos qui arrivent dans `target` : renumérotées après le plus grand numéro si elles suivent la convention de
        leur dossier, sinon gardent leur nom. `units` : (dossier d'origine, photo, nom de ce dossier)."""
        dst = self.dir(target.rel_path)
        rank = _next_rank(dst, target.name)
        conv = [u for u in units if _convention(u[0].stem[u[1].id], u[2])]
        width = max(3, len(str(rank + len(conv) - 1)))
        planned: set[str] = set()
        for src, p, folder_name in units:
            stem = src.stem[p.id]
            if _convention(stem, folder_name):
                new_stem = f"{target.name} - {rank:0{width}d}"
                rank += 1
            else:
                new_stem = stem
            self._check_free(plan, dst, [_renamed(n, stem, new_stem) for n in src.units[p.id]], planned)
            self._unit_moves(plan, src, p, target.rel_path, new_stem)

    # --- opérations ---

    def create_folder(self, parent_id: int, name: str) -> Plan:
        parent = self.folder(parent_id)
        name = check_name(name)
        rel = _join(parent.rel_path, name)
        plan = Plan("create_folder", f"Création du dossier « {rel} »", target=rel)
        if name.lower() in self.dir(parent.rel_path).taken:
            plan.error(f"« {name} » existe déjà dans {parent.rel_path or 'la racine'}")
        plan.steps.append(Step("mkdir", None, rel))
        plan.index["created"].append(rel)
        return plan

    def rename_folder(self, folder_id: int, name: str) -> Plan:
        f = self.folder(folder_id)
        self.not_root(f)
        name = check_name(name)
        old, new = f.rel_path, _join(_parent(f.rel_path), name)
        plan = Plan("rename_folder", f"Renommage du dossier « {old} » en « {name} »", target=new)
        if name == f.name:
            plan.error("le nom est inchangé")
            return plan
        parent = self.dir(_parent(old))
        if name.lower() in parent.taken and name.lower() != f.name.lower():
            plan.error(f"« {name} » existe déjà dans {_parent(old) or 'la racine'}")
        here = self.dir(old)
        plan.steps.append(Step("dir", old, new))
        self._move_dir_index(plan, old, new)
        # Photos du dossier nommées d'après lui (`<ancien nom> - 001.jpg`) : renommées d'après le nouveau nom.
        by_rel = {row[0]: row for row in plan.index["photos"]}
        planned: set[str] = set()
        for p in self.direct_photos(old):
            stem = here.stem[p.id]
            if not stem.startswith(f.name + " - "):
                continue
            new_stem = name + stem[len(f.name) :]
            names = [_renamed(n, stem, new_stem) for n in here.units[p.id]]
            for n in names:
                low = n.lower()
                if (low in here.taken and low not in {x.lower() for x in here.units[p.id]}) or low in planned:
                    plan.error(f"« {n} » existe déjà dans le dossier")
                planned.add(low)
            for n in here.units[p.id]:
                plan.steps.append(Step("file", _join(new, n), _join(new, _renamed(n, stem, new_stem))))
            row = by_rel[p.rel_path]
            row[1] = _join(new, _renamed(Path(p.rel_path).name, stem, new_stem))
            if p.raw_path:
                row[3] = _join(new, _renamed(_base(p.raw_path), stem, new_stem))
        return plan

    def move_folder(self, folder_id: int, parent_id: int) -> Plan:
        f = self.folder(folder_id)
        self.not_root(f)
        parent = self.folder(parent_id)
        old, new = f.rel_path, _join(parent.rel_path, f.name)
        plan = Plan(
            "move_folder", f"Déplacement du dossier « {old} » dans « {parent.rel_path or 'la racine'} »", target=new
        )
        if _within(parent.rel_path, old):
            plan.error("un dossier ne peut pas être déplacé dans lui-même ni dans un de ses sous-dossiers")
            return plan
        if parent.rel_path == _parent(old):
            plan.error("le dossier est déjà à cet endroit")
            return plan
        if f.name.lower() in self.dir(parent.rel_path).taken:
            plan.error(f"« {f.name} » existe déjà dans {parent.rel_path or 'la racine'}")
        self.dir(old)  # vérifie qu'il existe sur disque
        plan.steps.append(Step("dir", old, new))
        self._move_dir_index(plan, old, new)
        return plan

    def merge_folders(self, folder_id: int, into_id: int, token: str) -> Plan:
        src_f, dst_f = self.folder(folder_id), self.folder(into_id)
        self.not_root(src_f)
        plan = Plan(
            "merge_folders",
            f"Fusion du dossier « {src_f.rel_path} » dans « {dst_f.rel_path or 'la racine'} »",
            target=dst_f.rel_path,
        )
        if src_f.id == dst_f.id or _within(dst_f.rel_path, src_f.rel_path):
            plan.error("un dossier ne peut pas être fusionné dans lui-même ni dans un de ses sous-dossiers")
            return plan
        src, dst = self.dir(src_f.rel_path), self.dir(dst_f.rel_path)
        photos = self.direct_photos(src_f.rel_path)
        self._arrivals(plan, [(src, p, src_f.name) for p in photos], dst_f)
        planned = {st.dst.rsplit("/", 1)[-1].lower() for st in plan.steps}
        for name in src.dirs:
            if name.lower() in dst.taken or name.lower() in planned:
                plan.error(f"le sous-dossier « {name} » existe aussi dans « {dst_f.rel_path or 'la racine'} »")
            planned.add(name.lower())
            plan.steps.append(Step("dir", _join(src.rel, name), _join(dst.rel, name)))
            self._move_dir_index(plan, _join(src.rel, name), _join(dst.rel, name))
        for name in src.loose:
            if name.lower() in dst.taken or name.lower() in planned:
                plan.error(f"« {name} » existe aussi dans « {dst_f.rel_path or 'la racine'} »")
            planned.add(name.lower())
            plan.steps.append(Step("file", _join(src.rel, name), _join(dst.rel, name)))
        if src.meta:  # le dossier fusionné disparaît, son identité avec lui (dans la corbeille, pour l'annulation)
            plan.steps.append(Step("file", _join(src.rel, META), _join(TRASH, token, src.rel, META)))
        plan.steps.append(Step("rmdir", None, src.rel))
        plan.index["removed"].append(src.rel)
        return plan

    def delete_folder(self, folder_id: int, token: str) -> Plan:
        f = self.folder(folder_id)
        self.not_root(f)
        self.dir(f.rel_path)
        folders, photos = self.subtree(f.rel_path)
        plan = Plan("delete_folder", f"Suppression du dossier « {f.rel_path} » ({len(photos)} photos)")
        plan.steps.append(Step("dir", f.rel_path, _join(TRASH, token, f.rel_path)))
        plan.index["deleted"] = self._deleted(photos, folders, token)
        if photos:
            plan.warnings.append(f"{len(photos)} photos vont à la corbeille (restaurables en annulant l'opération)")
        return plan

    def delete_photos(self, uids: list[str], token: str) -> Plan:
        photos = self.photos_by_uid(uids)
        plan = Plan("delete_photos", f"Suppression de {_photos(len(photos))}")
        for p in photos:
            d = self.dir(_parent(p.rel_path))
            for name in d.units[p.id]:
                rel = _join(d.rel, name)
                plan.steps.append(Step("file", rel, _join(TRASH, token, rel)))
        plan.index["deleted"] = self._deleted(photos, [], token)
        return plan

    def move_photos(self, uids: list[str], into_id: int) -> Plan:
        photos = self.photos_by_uid(uids)
        target = self.folder(into_id)
        plan = Plan(
            "move_photos",
            f"Déplacement de {_photos(len(photos))} dans « {target.rel_path or 'la racine'} »",
            target=target.rel_path,
        )
        units = []
        for p in sorted(photos, key=lambda p: p.rel_path):
            rel = _parent(p.rel_path)
            if rel == target.rel_path:
                plan.error(f"{p.rel_path} est déjà dans ce dossier")
                continue
            units.append((self.dir(rel), p, _base(rel)))
        self._arrivals(plan, units, target)
        return plan

    def reorder(self, folder_id: int, uids: list[str]) -> Plan:
        """Renumérote les photos du dossier (`<nom> - 001`) dans l'ordre donné (homelab#422)."""
        f = self.folder(folder_id)
        self.not_root(f)
        d = self.dir(f.rel_path)
        photos = {p.uid: p for p in self.direct_photos(f.rel_path)}
        plan = Plan("reorder", f"Nouvel ordre des photos de « {f.rel_path} »", target=f.rel_path)
        if len(uids) != len(set(uids)) or set(uids) != set(photos):
            plan.error("l'ordre doit contenir chaque photo du dossier une fois (liste périmée : recharger)")
            return plan
        width = max(3, len(str(len(uids))))
        moves = []
        finals: set[str] = set()
        for i, uid in enumerate(uids, 1):
            p = photos[uid]
            stem, new_stem = d.stem[p.id], f"{f.name} - {i:0{width}d}"
            finals |= {_renamed(n, stem, new_stem).lower() for n in d.units[p.id]}
            if stem != new_stem:
                moves.append((p, stem, new_stem))
        others = {n.lower() for n in d.loose} | {n.lower() for n in d.dirs}
        for clash in sorted(finals & others):
            plan.error(f"« {clash} » existe déjà dans le dossier (fichier qui n'est pas une photo)")
        if not moves:
            plan.same = True
            plan.error("l'ordre est déjà celui-ci")
            return plan
        # Deux temps : noms provisoires cachés, puis noms définitifs (aucune collision entre photos du dossier).
        for i, (p, _stem, _new) in enumerate(moves):
            for n in d.units[p.id]:
                plan.steps.append(Step("file", _join(d.rel, n), _join(d.rel, f".galadriel-ordre-{i}-{n}")))
        for i, (p, stem, new_stem) in enumerate(moves):
            for n in d.units[p.id]:
                plan.steps.append(
                    Step("file", _join(d.rel, f".galadriel-ordre-{i}-{n}"), _join(d.rel, _renamed(n, stem, new_stem)))
                )
            new_rel = _join(d.rel, _renamed(Path(p.rel_path).name, stem, new_stem))
            new_raw = _join(d.rel, _renamed(_base(p.raw_path), stem, new_stem)) if p.raw_path else None
            plan.index["photos"].append([p.rel_path, new_rel, p.raw_path, new_raw])
        return plan

    def _deleted(self, photos: list[Photo], folders: list[Folder], token: str) -> dict:
        favs = set(self.s.scalars(select(Favorite.photo_id).where(Favorite.photo_id.in_([p.id for p in photos]))))
        return {
            "trash": token,
            "photos": [p.rel_path for p in photos],
            "uids": [p.uid for p in photos],
            "folders": [f.rel_path for f in folders],
            "favorites": [p.rel_path for p in photos if p.id in favs],
        }


# --- exécution des pas ------------------------------------------------------------------------------------------------


def _move_file(src: Path, dst: Path) -> None:
    """Déplace sans jamais écraser : lien dur puis suppression ; repli sur un renommage vérifié (système de fichiers
    sans liens durs)."""
    try:
        os.link(src, dst, follow_symlinks=False)
    except FileExistsError:
        raise
    except OSError:
        if os.path.lexists(dst):
            raise FileExistsError(dst) from None
        fsutil.rename(src, dst)
        return
    fsutil.unlink(src)


def _move_dir(src: Path, dst: Path) -> None:
    if os.path.lexists(dst):
        raise FileExistsError(dst)
    fsutil.rename(src, dst)


class Executor:
    def __init__(self, root: Path):
        self.root = root

    def path(self, rel: str | None) -> Path:
        assert rel is not None
        p = (self.root / rel).resolve() if rel else self.root.resolve()
        if not p.is_relative_to(self.root.resolve()):
            raise OpError(f"chemin hors de la bibliothèque : {rel}")
        return p

    def do(self, kind: str, src: str | None, dst: str) -> tuple[int | None, int | None]:
        d = self.path(dst)
        if dst.startswith(TRASH + "/"):
            d.parent.mkdir(parents=True, exist_ok=True)  # arborescence de la corbeille
            # PhotoPrism n'indexe pas un dossier qui contient `.ppignore` avec `*` (il ignore déjà les dossiers cachés)
            marker = self.root / ".galadriel" / ".ppignore"
            if not marker.exists():
                marker.write_text("*\n")
        if kind == "file":
            _move_file(self.path(src), d)
            st = d.stat()
            return st.st_size, st.st_mtime_ns
        if kind == "dir":
            _move_dir(self.path(src), d)
        elif kind == "mkdir":
            d.mkdir()
        elif kind == "rmdir":
            d.rmdir()
        else:
            raise ValueError(kind)
        return None, None

    def undo(self, kind: str, src: str | None, dst: str) -> None:
        """Pas inverse : `dst` revient à `src`."""
        if kind == "file":
            _move_file(self.path(dst), self.path(src))
        elif kind == "dir":
            _move_dir(self.path(dst), self.path(src))
        elif kind == "mkdir":
            self.path(dst).rmdir()
        elif kind == "rmdir":
            self.path(dst).mkdir()


# --- index ------------------------------------------------------------------------------------------------------------


class Index:
    """Met l'index à jour d'après le `index` d'un plan, dans un sens ou dans l'autre (annulation)."""

    def __init__(self, s: Session, root: Path):
        self.s = s
        self.root = root
        self._folders: dict[str, int] = {}

    def folder_id(self, rel: str) -> int:
        if rel in self._folders:
            return self._folders[rel]
        fid = self.s.scalar(select(Folder.id).where(Folder.rel_path == rel))
        if fid is None:
            parent = None if rel == "" else self.folder_id(_parent(rel))
            folder = Folder(rel_path=rel, name=_base(rel), parent_id=parent)
            self.s.add(folder)
            self.s.flush()
            fid = folder.id
        self._folders[rel] = fid
        return fid

    def apply(self, idx: dict, reverse: bool) -> list[tuple[str, str]]:
        """Rend les identifiants renommés (ancien, nouveau) pour les miniatures."""
        s = self.s
        flip = (lambda a, b: (b, a)) if reverse else (lambda a, b: (a, b))
        if not reverse:
            for rel in idx.get("created", []):
                self.folder_id(rel)
        else:
            for rel in idx.get("removed", []):
                self.folder_id(rel)

        # Dossiers : deux temps (chemins provisoires) pour qu'aucun chemin ne soit pris deux fois en cours de route.
        pairs = [flip(o, n) for o, n in idx.get("folders", [])]
        rows = []
        for old, new in pairs:
            f = s.scalar(select(Folder).where(Folder.rel_path == old))
            if f is None:
                continue
            f.rel_path = f"\x00{f.id}"
            rows.append((f, new))
        s.flush()
        for f, new in sorted(rows, key=lambda r: _depth(r[1])):
            stale = s.scalar(select(Folder).where(Folder.rel_path == new))
            if stale is not None:  # dossier vide resté dans l'index : remplacé
                s.delete(stale)
                s.flush()
            f.rel_path, f.name = new, _base(new)
            f.parent_id = None if new == "" else self.folder_id(_parent(new))
            self._folders[new] = f.id
            s.flush()

        # Photos : même principe ; l'identifiant suit le chemin.
        renames: list[tuple[str, str]] = []
        moved = []
        for row in idx.get("photos", []):
            old, new = flip(row[0], row[1])
            new_raw = row[2] if reverse else row[3]
            p = s.scalar(select(Photo).where(Photo.rel_path == old))
            if p is None:
                continue
            renames.append((p.uid, photo_id(PurePosixPath(new))))
            p.rel_path, p.uid = f"\x00{p.id}", f"~{p.id:015d}"[-16:]
            moved.append((p, new, new_raw))
        s.flush()
        for p, new, new_raw in moved:
            p.rel_path, p.uid, p.raw_path = new, photo_id(PurePosixPath(new)), new_raw
            p.folder_id = self.folder_id(_parent(new))
            p.search_text = photo_search_text(p, PurePosixPath(new))
        s.flush()

        deleted = idx.get("deleted")
        if deleted and not reverse:
            ids = list(s.scalars(select(Photo.id).where(Photo.rel_path.in_(deleted["photos"]))))
            for i in range(0, len(ids), 500):
                s.execute(delete(Photo).where(Photo.id.in_(ids[i : i + 500])))
            for rel in sorted(deleted["folders"], key=_depth, reverse=True):
                s.execute(delete(Folder).where(Folder.rel_path == rel))
        if not reverse:
            for rel in idx.get("removed", []):
                s.execute(delete(Folder).where(Folder.rel_path == rel))
        else:
            for rel in sorted(idx.get("created", []), key=_depth, reverse=True):
                f = s.scalar(select(Folder).where(Folder.rel_path == rel))
                if f is not None and not self._used(f.id):
                    s.delete(f)
        s.flush()
        self.cleanup()
        return [r for r in renames if r[0] != r[1]]

    def _used(self, fid: int) -> bool:
        return bool(
            self.s.scalar(select(exists().where(Photo.folder_id == fid)))
            or self.s.scalar(select(exists().where(Folder.parent_id == fid)))
        )

    def cleanup(self) -> None:
        """Dossiers vides dont le répertoire n'existe plus ; tags qui ne servent plus."""
        s = self.s
        while True:
            child = aliased(Folder)
            rows = s.execute(
                select(Folder.id, Folder.rel_path).where(
                    Folder.rel_path != "",
                    ~exists().where(Photo.folder_id == Folder.id),
                    ~exists().where(child.parent_id == Folder.id),
                )
            ).all()
            gone = [fid for fid, rel in rows if not (self.root / rel).is_dir()]
            if not gone:
                break
            s.execute(delete(Folder).where(Folder.id.in_(gone)))
        s.execute(
            delete(Tag).where(~exists().where(PhotoTag.tag_id == Tag.id), ~exists().where(AlbumTag.tag_id == Tag.id))
        )


# --- service ----------------------------------------------------------------------------------------------------------


@dataclass
class Request:
    """Demande d'opération (API) ; les champs utiles dépendent de `kind`."""

    kind: str
    folder: int | None = None
    parent: int | None = None
    into: int | None = None
    name: str | None = None
    uids: list[str] | None = None


KINDS = {
    "create_folder",
    "rename_folder",
    "move_folder",
    "merge_folders",
    "delete_folder",
    "delete_photos",
    "move_photos",
    "reorder",
}


class LibraryOps:
    def __init__(
        self,
        db: Database,
        library: Path,
        thumbs_root: Path,
        previews: Path,
        trash: Trash,
        *,
        trash_days: float | None = None,
        reindex: Callable[[list[str]], None] | None = None,
        notify: Callable[[dict], None] | None = None,
    ):
        self.db = db
        self.library = library
        self.lock = write_lock(library)  # une écriture à la fois dans cette bibliothèque
        self.thumbs = thumbs_root
        self.previews = previews
        self.trash = trash
        self.trash_days = trash_days  # None : la corbeille ne se vide qu'à la demande
        # Réindexation de photos remises en place (annulation d'une suppression) : un scan ciblé.
        self.reindex = reindex
        # Connecteurs (PhotoPrism, Nextcloud) : prévenus après chaque opération faite ou annulée.
        self.notify = notify

    # --- plan ---

    def plan(self, s: Session, req: Request, token: str = "") -> Plan:
        if req.kind not in KINDS:
            raise OpError(f"opération inconnue : {req.kind}")
        if not self.library.is_dir():
            raise OpError("bibliothèque introuvable")
        p = Planner(s, self.library)

        def need(v, what):
            if v is None:
                raise OpError(f"{what} manquant")
            return v

        match req.kind:
            case "create_folder":
                return p.create_folder(need(req.parent, "dossier parent"), need(req.name, "nom"))
            case "rename_folder":
                return p.rename_folder(need(req.folder, "dossier"), need(req.name, "nom"))
            case "move_folder":
                return p.move_folder(need(req.folder, "dossier"), need(req.parent, "dossier d'arrivée"))
            case "merge_folders":
                return p.merge_folders(
                    need(req.folder, "dossier"), need(req.into, "dossier d'arrivée"), token or "aperçu"
                )
            case "delete_folder":
                return p.delete_folder(need(req.folder, "dossier"), token or "aperçu")
            case "delete_photos":
                return p.delete_photos(need(req.uids, "photos"), token or "aperçu")
            case "move_photos":
                return p.move_photos(need(req.uids, "photos"), need(req.into, "dossier d'arrivée"))
            case _:
                return p.reorder(need(req.folder, "dossier"), need(req.uids, "ordre"))

    def preview(self, req: Request) -> dict:
        with self.db.session() as s:
            return self.plan(s, req).preview()

    # --- exécution ---

    def run(self, req: Request, username: str | None) -> dict:
        if not self.lock.acquire(blocking=False):
            raise OpBusy("un scan, une écriture ou une autre opération est en cours")
        try:
            token = new_token()
            with self.db.session() as s:
                plan = self.plan(s, req, token)
            if plan.errors:
                raise OpError(plan.errors[0])
            op = self._execute(plan, username)
        finally:
            self.lock.release()
        self._notify(op)
        return op

    def _execute(self, plan: Plan, username: str | None, undo_of: int | None = None) -> dict:
        """Journal d'intention, pas sur les fichiers (défaits en cas d'erreur), puis index et statut ensemble."""
        ex = Executor(self.library)
        reverse = undo_of is not None
        with self.db.session() as s:
            op = LibraryOp(
                kind="undo" if reverse else plan.kind,
                status=OpStatus.RUNNING,
                summary=plan.summary[:500],
                username=username,
                created_at=now(),
                undo_of=undo_of,
                data=json.dumps({**plan.index, "target": plan.target}, ensure_ascii=False),
            )
            s.add(op)
            s.flush()
            op_id = op.id
            for i, st in enumerate(plan.steps):
                s.add(LibraryOpItem(op_id=op_id, seq=i, kind=st.kind, src=st.src, dst=st.dst))
        done: list[tuple[int, Step, tuple]] = []
        try:
            for i, st in enumerate(plan.steps):
                done.append((i, st, ex.do(st.kind, st.src, st.dst)))
        except Exception as e:
            self._rollback(ex, done)
            self._fail(op_id, f"pas {len(done) + 1} : {e}")
            log.exception("opération %s en échec, fichiers revenus en place", op_id)
            raise OpError(f"échec, rien n'a été modifié : {e}") from None
        try:
            with self.db.session() as s:
                renames = Index(s, self.library).apply(plan.index, reverse=reverse)
                for i, _st, (size, mtime) in done:
                    item = s.get(LibraryOpItem, (op_id, i))
                    item.done, item.size, item.mtime_ns = True, size, mtime
                op = s.get(LibraryOp, op_id)
                op.status, op.finished_at = OpStatus.DONE, now()
                if reverse:
                    original = s.get(LibraryOp, undo_of)
                    original.status, original.undone_by = OpStatus.UNDONE, op_id
        except Exception as e:
            self._rollback(ex, done)
            self._fail(op_id, f"index : {e}")
            log.exception("opération %s : index en échec, fichiers revenus en place", op_id)
            raise OpError(f"échec de la mise à jour de l'index, rien n'a été modifié : {e}") from None
        self._rename_thumbs(renames)
        deleted = plan.index.get("deleted")
        if deleted and reverse:
            self.trash.give_back_thumbs(deleted["trash"], deleted["uids"])
            self._restore(deleted)
        elif deleted:
            self.trash.keep_thumbs(deleted["trash"], ((u, u) for u in deleted["uids"]))
        self._write_meta(plan)
        with self.db.session() as s:
            return self._dto(s, s.get(LibraryOp, op_id))

    def _write_meta(self, plan: Plan) -> None:
        """`.galadriel.json` des dossiers touchés qui en ont un, d'après l'index à jour (homelab#509) :
        favoris qui ont suivi leurs photos. Après coup et hors du journal : il se refait d'après la base, une erreur
        n'est que journalisée."""
        touched: set[str] = set()
        for st in plan.steps:
            for rel in (st.src, st.dst):
                if rel is None or rel == TRASH or rel.startswith(TRASH + "/"):
                    continue
                touched.add(_parent(rel))
                if st.kind in ("dir", "mkdir"):
                    touched.add(rel)
        touched.update(plan.index.get("created", []))
        try:
            with self.db.session() as s:
                folder_meta.sync(s, self.library, touched, create=False)
        except Exception:  # noqa: BLE001 - l'opération est faite ; le fichier sera refait avant la publication
            log.exception("%s des dossiers touchés non écrits", META)

    def _rollback(self, ex: Executor, done: list) -> None:
        for _i, st, _stat in reversed(done):
            try:
                ex.undo(st.kind, st.src, st.dst)
            except Exception:  # noqa: BLE001 - on continue : ce qui reste est signalé dans les journaux
                log.exception("retour en arrière impossible : %s %s -> %s", st.kind, st.src, st.dst)

    def _fail(self, op_id: int, error: str) -> None:
        with self.db.session() as s:
            op = s.get(LibraryOp, op_id)
            op.status, op.finished_at, op.error = OpStatus.FAILED, now(), error[:2000]

    def _rename_thumbs(self, renames: list[tuple[str, str]]) -> None:
        """Les miniatures suivent leurs photos. Deux temps, comme les fichiers : quand deux photos échangent leurs noms,
        un renommage direct écraserait la miniature de l'autre. Les images préparées (RAW, partages) sont à refaire."""
        moves = []
        for old, new in renames:
            for size in thumbs.SIZES:
                src = thumbs.thumb_path(self.thumbs, old, size)
                if src.is_file():
                    tmp = src.with_suffix(".move")
                    fsutil.replace(src, tmp)
                    moves.append((tmp, thumbs.thumb_path(self.thumbs, new, size)))
        for tmp, dst in moves:
            dst.parent.mkdir(parents=True, exist_ok=True)
            fsutil.replace(tmp, dst)
        for uid in {u for pair in renames for u in pair}:
            for f in (self.previews / uid[:2]).glob(f"{uid}*"):  # variantes « -sans-gps », « -sans-noms » comprises
                fsutil.unlink(f, missing_ok=True)

    def _restore(self, deleted: dict) -> None:
        """Après une restauration : réindexe les photos remises en place, puis rétablit leurs favoris."""
        if self.reindex is not None and deleted.get("photos"):
            try:
                self.reindex(deleted["photos"])
            except Exception:  # noqa: BLE001 - fichiers en place ; un scan les reprendra
                log.exception("réindexation après restauration en échec : un scan la refera")
        with self.db.session() as s:
            for rel in deleted.get("favorites", []):
                pid = s.scalar(select(Photo.id).where(Photo.rel_path == rel))
                if pid is not None and s.get(Favorite, pid) is None:
                    s.add(Favorite(photo_id=pid))

    def _notify(self, op: dict) -> None:
        if self.notify is not None:
            try:
                self.notify(op)
            except Exception:  # noqa: BLE001 - un connecteur en panne ne défait pas l'opération
                log.exception("connecteurs : notification en échec")

    # --- annulation ---

    def undo_check(self, op_id: int) -> tuple[LibraryOp, Plan, list[str]]:
        """Plan inverse et problèmes qui empêchent l'annulation."""
        with self.db.session() as s:
            op = s.get(LibraryOp, op_id)
            if op is None:
                raise OpError("opération introuvable")
            problems: list[str] = []
            if op.kind == "undo":
                problems.append("une annulation ne s'annule pas")
            elif op.kind == MISSING:
                problems.append("ces photos ont été supprimées hors de GalWin : il n'y a pas de fichier à restaurer")
            elif op.status is OpStatus.UNDONE:
                problems.append("opération déjà annulée")
            elif op.status is not OpStatus.DONE:
                problems.append("seule une opération faite s'annule")
            if op.purged:
                problems.append("corbeille vidée : les fichiers ne sont plus récupérables")
            ex = Executor(self.library)
            items = list(op.items)
            steps = [Step(it.kind, it.src, it.dst) for it in reversed(items)]
            if not problems and op.kind == "edit":
                problems = _check_edit(ex, json.loads(op.data or "{}").get("edit", {}))
            elif not problems:
                problems = _simulate_undo(ex, items)
            index = json.loads(op.data or "{}")
            plan = Plan(op.kind, f"Annulation : {op.summary}"[:500], index=index)
            # Pas inverses : un pas inverse se joue avec `Executor.undo`, on garde donc le pas d'origine.
            plan.steps = steps
            return op, plan, problems[:PREVIEW_SAMPLE]

    def undo_preview(self, op_id: int) -> dict:
        op, plan, problems = self.undo_check(op_id)
        return {"id": op_id, "summary": plan.summary, "ok": not problems, "problems": problems}

    def undo(self, op_id: int, username: str | None) -> dict:
        if not self.lock.acquire(blocking=False):
            raise OpBusy("un scan, une écriture ou une autre opération est en cours")
        try:
            op, plan, problems = self.undo_check(op_id)
            if problems:
                raise OpError(problems[0])
            if op.kind == "edit":
                result = self._undo_edit(op_id, username)
            else:
                result = self._execute_undo(plan, username, op_id)
        finally:
            self.lock.release()
        self._notify(result)
        return result

    def journal(self, username: str | None, summary: str) -> EditJournal:
        """Journal d'une écriture de métadonnées (writer.write) : annulable comme une opération sur les fichiers."""
        return EditJournal(self, username, summary)

    def _undo_edit(self, op_id: int, username: str | None) -> dict:
        """Rétablit les valeurs relevées avant la modification, vérifie en relisant, puis met l'index à jour."""
        with self.db.session() as s:
            op = s.get(LibraryOp, op_id)
            data = json.loads(op.data or "{}")
            summary = op.summary
        files: dict = data.get("edit", {})
        ex = Executor(self.library)
        errors: list[str] = []
        items: list[tuple[str, str, str | None]] = []  # (pas, fichier, corbeille)
        token = new_token()
        with ExifTool() as et:
            for rel, snap in files.items():
                path = ex.path(rel)
                if snap.get("created"):  # XMP annexe créé par la modification : à la corbeille
                    trash = _join(TRASH, token, rel)
                    ex.do("file", rel, trash)
                    items.append(("file", rel, trash))
                    continue
                tags = snap.get("tags", [])
                values = snap.get("values", {})
                et.run(["-overwrite_original", "-charset", "filename=utf8", *(f"-{t}=" for t in tags), str(path)])
                if values:
                    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tmp:
                        json.dump([{"SourceFile": str(path), **values}], tmp, ensure_ascii=False)
                    try:
                        et.run(
                            ["-overwrite_original", "-n", "-charset", "filename=utf8", f"-json={tmp.name}", str(path)]
                        )
                    finally:
                        fsutil.unlink(tmp.name, missing_ok=True)
                if _read_tags(et, [path], tags).get(str(path), {}) != values:
                    errors.append(f"{rel} : valeurs non rétablies")
                items.append(("meta", rel, None))
            with self.db.session() as s:
                ids = list(s.scalars(select(Photo.id).where(Photo.rel_path.in_(data.get("photos", [])))))
            writer_mod.refresh(self.db, self.library, ids, et)
            if any("EXIF:Orientation" in snap.get("tags", []) for snap in files.values()):
                writer_mod.remake_thumbs(self.db, self.library, self.thumbs, ids)  # rotation annulée : miniatures
        with self.db.session() as s:
            undo = LibraryOp(
                kind="undo",
                status=OpStatus.FAILED if errors else OpStatus.DONE,
                summary=f"Annulation : {summary}"[:500],
                username=username,
                created_at=now(),
                finished_at=now(),
                undo_of=op_id,
                error="; ".join(errors)[:2000] or None,
                data=json.dumps({"photos": data.get("photos", [])}, ensure_ascii=False),
            )
            s.add(undo)
            s.flush()
            for i, (kind, rel, trash) in enumerate(items):
                dst = trash or rel
                st = ex.path(dst).stat()
                s.add(
                    LibraryOpItem(
                        op_id=undo.id,
                        seq=i,
                        kind=kind,
                        src=rel if trash else None,
                        dst=dst,
                        size=st.st_size,
                        mtime_ns=st.st_mtime_ns,
                        done=True,
                    )
                )
            if not errors:
                original = s.get(LibraryOp, op_id)
                original.status, original.undone_by = OpStatus.UNDONE, undo.id
            s.flush()
            result = self._dto(s, undo)
        if errors:
            raise OpError(f"annulation incomplète : {errors[0]}")
        return result

    def _execute_undo(self, plan: Plan, username: str | None, op_id: int) -> dict:
        """Comme `_execute`, avec les pas joués à l'envers (inverse de chaque pas d'origine)."""
        inverse = Plan(plan.kind, plan.summary, index=plan.index)
        inverse.steps = [_invert(st) for st in plan.steps]
        return self._execute(inverse, username, undo_of=op_id)

    # --- reprise et corbeille ---

    def recover(self) -> int:
        """Au démarrage : défait les opérations restées « en cours » (arrêt brutal pendant l'exécution)."""
        ex = Executor(self.library)
        n = 0
        with self.db.session() as s:
            running = list(s.scalars(select(LibraryOp).where(LibraryOp.status == OpStatus.RUNNING)))
            for op in running:
                for it in reversed(op.items):
                    try:
                        d = ex.path(it.dst)
                        src = ex.path(it.src) if it.src else None
                        if it.kind in ("file", "dir") and os.path.lexists(d) and src and not os.path.lexists(src):
                            ex.undo(it.kind, it.src, it.dst)
                        elif it.kind == "file" and src and os.path.lexists(d) and os.path.lexists(src):
                            if os.path.samefile(src, d):  # lien dur posé, original pas encore retiré
                                os.unlink(d)
                        elif it.kind == "mkdir" and d.is_dir() and not any(d.iterdir()):
                            d.rmdir()
                        elif it.kind == "rmdir" and not os.path.lexists(d):
                            d.mkdir()
                    except Exception:  # noqa: BLE001
                        log.exception("reprise de l'opération %s : pas %s non défait", op.id, it.seq)
                op.status, op.finished_at = OpStatus.FAILED, now()
                op.error = "interrompue (arrêt de l'application) : fichiers remis en place au redémarrage"
                if op.undo_of:
                    s.get(LibraryOp, op.undo_of).undone_by = None
                n += 1
        return n

    def purge(self) -> int:
        """Vide la corbeille des suppressions plus anciennes que `trash_days`, s'il est donné, et retire les dossiers
        vides laissés par les opérations annulées."""
        limit = None if self.trash_days is None else now() - timedelta(days=self.trash_days)
        n = 0
        with self.db.session() as s:
            ops = s.scalars(select(LibraryOp).where(LibraryOp.kind.in_(DELETES), LibraryOp.purged.is_(False)))
            for op in ops:
                token = (json.loads(op.data or "{}").get("deleted") or {}).get("trash")
                if not token:
                    continue
                if op.status is not OpStatus.DONE:
                    if (trash := self.trash.files(token)).is_dir():
                        _remove_empty_dirs(trash)
                elif limit is not None and op.created_at < limit:
                    self.trash.erase(op)
                    op.purged = True
                    n += 1
        return n

    def empty_trash(self, ids: list[int]) -> dict:
        """Supprime **pour de bon** ces entrées de la corbeille, à la demande du propriétaire. Une entrée déjà vidée ou
        restaurée entre-temps est ignorée."""
        if not self.lock.acquire(blocking=False):
            raise OpBusy("un scan, une écriture ou une autre opération est en cours")
        emptied = photos = 0
        try:
            for op_id in ids:
                with self.db.session() as s:
                    op = s.get(LibraryOp, op_id)
                    if op is None or op.kind not in (*DELETES, MISSING) or op.status is not OpStatus.DONE or op.purged:
                        continue
                    photos += self.trash.erase(op)
                    op.purged = True
                    emptied += 1
        except (OSError, ValueError) as e:
            log.exception("corbeille : vidage en échec")
            raise OpError(f"corbeille vidée en partie seulement ({emptied} suppression(s)) : {e}") from None
        finally:
            self.lock.release()
        return {"emptied": emptied, "photos": photos}

    def maybe_purge(self) -> None:
        """Vide la corbeille expirée si personne n'écrit dans la bibliothèque (sinon, plus tard)."""
        if self.lock.acquire(blocking=False):
            try:
                self.purge()
            except Exception:  # noqa: BLE001 - réessayé au prochain passage
                log.exception("corbeille : vidage en échec")
            finally:
                self.lock.release()

    # --- journal ---

    def history(self, *, folder: str | None = None, photo: str | None = None, limit: int = 100) -> list[dict]:
        with self.db.session() as s:
            q = select(LibraryOp).order_by(LibraryOp.id.desc()).limit(min(limit, 500))
            paths = [p for p in (folder, photo) if p is not None]
            if paths:
                conds = []
                for rel in paths:
                    like = rel.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                    for col in (LibraryOpItem.src, LibraryOpItem.dst):
                        conds += [col == rel, col.like(f"{like}/%", escape="\\")]
                        if photo is not None:
                            stem = rel.rsplit(".", 1)[0]
                            conds.append(col.like(stem.replace("%", "\\%").replace("_", "\\_") + ".%", escape="\\"))
                ids = select(LibraryOpItem.op_id).where(or_(*conds))
                q = q.where(LibraryOp.id.in_(ids))
            found = list(s.scalars(q))
            more = history.details(s, found)
            return [{**self._dto(s, op), "detail": more[op.id]} for op in found]

    def _dto(self, s: Session, op: LibraryOp) -> dict:
        data = json.loads(op.data or "{}")
        deleted = data.get("deleted") or {}
        undoable = op.kind not in ("undo", MISSING) and op.status is OpStatus.DONE and not op.purged
        expires = (
            (op.created_at + timedelta(days=self.trash_days)).isoformat()
            if deleted and self.trash_days is not None and op.status is OpStatus.DONE and not op.purged
            else None
        )
        return {
            "id": op.id,
            "kind": op.kind,
            "status": op.status.value,
            "summary": op.summary,
            "user": op.username,
            "created_at": op.created_at.isoformat(),
            "finished_at": op.finished_at.isoformat() if op.finished_at else None,
            "undo_of": op.undo_of,
            "undone_by": op.undone_by,
            "error": op.error,
            # fichiers touchés, sans compter les noms provisoires de l'ordre (deux pas par fichier)
            "files": sum(
                1 for it in op.items if it.kind in ("file", "meta") and ".galadriel-ordre-" not in (it.src or "")
            ),
            "photos": sum(len(d.get("photos", [])) for d in (data, deleted, data.get("missing") or {})),
            "undoable": undoable,
            "purged": op.purged,
            "trash_until": expires,
            "target": data.get("target"),
        }


def _read_tags(et: ExifTool, paths: list[Path], tags: list[str]) -> dict[str, dict]:
    """Valeurs actuelles de champs précis (noms de groupe exiftool `-G1`, valeurs brutes `-n`), par fichier."""
    if not paths or not tags:
        return {str(p): {} for p in paths}
    body = et.run(["-j", "-G1", "-n", "-charset", "filename=utf8", *(f"-{t}" for t in tags), *map(str, paths)])
    rows = json.loads(body) if body.strip() else []
    out = {str(p): {} for p in paths}
    by_posix = {p.as_posix(): str(p) for p in paths}  # exiftool reports SourceFile with `/` on Windows too
    for row in rows:
        src = by_posix.get(str(row.pop("SourceFile", None)).replace("\\", "/"))
        if src is not None:
            out[src] = row
    return out


def _check_edit(ex: Executor, files: dict) -> list[str]:
    """Une modification s'annule tant que les champs qu'elle a écrits ont encore la valeur qu'elle leur a donnée
    (la date du fichier peut avoir changé : une autre modification de ces champs, déjà annulée, par exemple)."""
    # Retraits de tags journalisés sous un nom de champ faux (`XMP-dc:Subject-`) avant la correction de
    # `writer._TAG_ARG` : la valeur d'avant n'a pas été relevée, il n'y a rien à rétablir.
    if any("XMP-dc:Subject-" in (t := snap.get("tags", [])) and "XMP-dc:Subject" not in t for snap in files.values()):
        return ["les tags retirés n'avaient pas été notés par cette ancienne version : à remettre à la main"]
    problems: list[str] = []
    with ExifTool() as et:
        for rel, snap in files.items():
            path = ex.path(rel)
            if not path.is_file():
                problems.append(f"{rel} n'existe plus")
            elif not snap.get("created") and _read_tags(et, [path], snap["tags"]).get(str(path)) != snap.get("after"):
                problems.append(f"{rel} a été modifié depuis")
    return problems


class EditJournal:
    """Relève, avant une écriture de métadonnées, la valeur des champs qu'elle touche ; l'inscrit ensuite au journal
    (opération `edit`, un pas `meta` par fichier écrit, avec son état après l'écriture)."""

    def __init__(self, ops: LibraryOps, username: str | None, summary: str):
        self.ops, self.username, self.summary = ops, username, summary
        self.op_id: int | None = None  # renseigné une fois l'opération inscrite (pour proposer « Annuler »)

    def _rel(self, library: Path, path: Path) -> str:
        return path.resolve().relative_to(library.resolve()).as_posix()

    def snapshot(self, et: ExifTool, library: Path, targets: list[Target], change: Change) -> dict:
        out: dict = {}
        groups: dict[tuple[str, ...], list[tuple[Path, Target]]] = {}
        for t in targets:
            if t.create_sidecar:
                if t.sidecar is not None:
                    out[self._rel(library, t.sidecar)] = {"created": True, "photo": self._rel(library, t.src)}
                continue
            if not t.src.is_file():
                continue
            path = t.sidecar or t.src
            groups.setdefault(tuple(touched_tags(change, t.sidecar is None)), []).append((path, t))
        for tags, files in groups.items():
            values = _read_tags(et, [p for p, _ in files], list(tags))
            for path, t in files:
                out[self._rel(library, path)] = {
                    "tags": list(tags),
                    "values": values.get(str(path), {}),
                    "photo": self._rel(library, t.src),
                }
        return out

    def record(
        self, et: ExifTool, library: Path, targets: list[Target], before: dict, change: Change, result: WriteResult
    ) -> None:
        failed = {f["uid"] for f in result.failed}
        written = dict(before)
        ok_photos = {self._rel(library, t.src) for t in targets if t.uid not in failed and t.src.is_file()}
        files = {rel: snap for rel, snap in written.items() if snap["photo"] in ok_photos and (library / rel).is_file()}
        if not files:
            return
        # Valeurs après l'écriture : une annulation n'est possible que tant que ces champs n'ont pas changé.
        for tags in {tuple(snap.get("tags", [])) for snap in files.values() if not snap.get("created")}:
            paths = [library / rel for rel, snap in files.items() if tuple(snap.get("tags", [])) == tags]
            after = _read_tags(et, paths, list(tags))
            for path in paths:
                files[self._rel(library, path)]["after"] = after.get(str(path), {})
        with self.ops.db.session() as s:
            op = LibraryOp(
                kind="edit",
                status=OpStatus.DONE,
                summary=self.summary[:500],
                username=self.username,
                created_at=now(),
                finished_at=now(),
                data=json.dumps({"edit": files, "photos": sorted(ok_photos)}, ensure_ascii=False),
            )
            s.add(op)
            s.flush()
            self.op_id = op.id
            for i, rel in enumerate(sorted(files)):
                st = (library / rel).stat()
                s.add(
                    LibraryOpItem(
                        op_id=op.id,
                        seq=i,
                        kind="meta",
                        src=None,
                        dst=rel,
                        size=st.st_size,
                        mtime_ns=st.st_mtime_ns,
                        done=True,
                    )
                )


def _simulate_undo(ex: Executor, items: list[LibraryOpItem]) -> list[str]:
    """Joue l'annulation sur un état virtuel des chemins de l'opération : chaque pas inverse doit trouver sa source et
    une cible libre *à ce moment-là* (un nom libéré par un pas précédent compte comme libre ; une chaîne de renommages,
    comme l'ordre, passe par des noms provisoires). Seuls les noms finaux sont comparés au disque (taille, date).
    """
    problems: list[str] = []
    state: dict[str, bool] = {}

    def exists(rel: str) -> bool:
        if rel not in state:
            state[rel] = os.path.lexists(ex.path(rel))
        return state[rel]

    later_src = {}
    for it in items:
        if it.src is not None:
            later_src[it.src] = it.seq
    for it in reversed(items):
        try:
            ex.path(it.dst)
            if it.src is not None:
                ex.path(it.src)
        except OpError as e:
            problems.append(str(e))
            continue
        final = later_src.get(it.dst, -1) <= it.seq  # aucun pas suivant ne repart de ce nom
        if it.kind in ("file", "dir"):
            if not exists(it.dst):
                problems.append(f"{it.dst} n'existe plus")
            elif it.kind == "file" and final:
                st = ex.path(it.dst).stat()
                if (st.st_size, st.st_mtime_ns) != (it.size, it.mtime_ns):
                    problems.append(f"{it.dst} a été modifié depuis")
            if it.src is not None and exists(it.src) and not _same_case_rename(it.src, it.dst):
                problems.append(f"{it.src} est de nouveau occupé")
            state[it.dst], state[it.src or ""] = False, True
        elif it.kind == "meta":
            if not exists(it.dst):
                problems.append(f"{it.dst} n'existe plus")
            else:
                st = ex.path(it.dst).stat()
                if (st.st_size, st.st_mtime_ns) != (it.size, it.mtime_ns):
                    problems.append(f"{it.dst} a été modifié depuis")
        elif it.kind == "mkdir":
            d = ex.path(it.dst)
            if exists(it.dst) and d.is_dir() and any(d.iterdir()):
                problems.append(f"le dossier {it.dst} n'est plus vide")
            state[it.dst] = False
        elif it.kind == "rmdir":
            if exists(it.dst):
                problems.append(f"{it.dst} existe de nouveau")
            state[it.dst] = True
    return list(dict.fromkeys(problems))


def _invert(st: Step) -> Step:
    """Pas qui défait `st`, à jouer avec `Executor.do`."""
    if st.kind in ("file", "dir"):
        return Step(st.kind, st.dst, st.src or "")
    return Step("rmdir" if st.kind == "mkdir" else "mkdir", None, st.dst)


def _same_case_rename(a: str | None, b: str | None) -> bool:
    return bool(a and b and a.lower() == b.lower())


def _remove_empty_dirs(path: Path) -> None:
    for dirpath, _dirs, _files in os.walk(path, topdown=False):
        try:
            os.rmdir(dirpath)
        except OSError:
            pass
