"""Ouverture d'un lot : boîte d'arrivée → atelier.

- **Un sous-dossier d'`inbox` = un lot** de la boîte d'arrivée ; les fichiers posés à la racine en forment un aussi.
- **Une analyse pour toute la boîte d'arrivée** (homelab#481) : un RAW et un JPEG de même nom de base, dans deux
  dossiers d'un même compte (`<compte> - <partage>`), forment une seule photo, dans le lot du JPEG ; arrivés l'un après
  l'autre, le second rejoint le premier là où il est.
- **Un lot de l'atelier par mois de prise de vue** (homelab#480) : chaque photo va dans `<YYYY-MM> - <dossier>`
  (`<YYYY-MM>` pour la racine), d'après son EXIF (`DateTimeOriginal`, sinon `CreateDate`, lu sur le JPEG, sinon sur le
  RAW), sinon la date de modification du fichier. Tous les fichiers d'une photo (même nom de base) vont ensemble.
- Ouvrir un lot **déplace ses fichiers** dans `GALADRIEL_ATELIER/<lot du mois>/`, fichier par fichier : lien dur puis
  suppression (même système de fichiers), sinon copie, `fsync`, contrôle de taille, puis suppression (deux montages
  Docker distincts). Le dossier d'`inbox` est supprimé une fois vide.
- **Lot du mois déjà présent dans l'atelier** : les fichiers s'y ajoutent (il reste ouvert jusqu'à l'export) ; la date
  de chaque nouvelle photo est rendue pour la placer dans l'ordre du lot sans le retrier.
  Un fichier dont le nom existe déjà change de nom de base avec toute sa photo : `a.jpg` + `a.dng` → `a (2).jpg` +
  `a (2).dng`.
- **Fichiers incomplets laissés dans `inbox`**, repris à l'ouverture suivante : modifiés depuis moins de
  `stable_seconds` (date de modification ou de changement d'état, renommage compris), temporaires Syncthing, image
  illisible (JPEG et autres : décodage réduit ; RAW TIFF : données entièrement présentes).
- **Noms portables** (homelab#507) : l'atelier est partagé avec le PC GalWin, sous Windows. Un nom que Windows refuse
  (`:`, `?`, nom réservé, point final…) est remplacé (`app.portable`), et un nom qui ne diffère d'un autre que par la
  casse est traité comme un conflit, photo entière renommée.
- Fichiers non pris en charge : déplacés avec le lot et signalés. Les `.json` restent dans `inbox` (nom réservé aux
  JSON des photos). Les sous-dossiers d'un lot sont signalés et laissés en place ; les fichiers cachés sont ignorés.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import tifffile
from PIL import Image

from .. import fsutil
from ..images import RAW_EXTS, is_supported
from ..portable import portable
from .files import Atelier
from .groups import check_photo_key
from .shots import Shots

STABLE_SECONDS = 30
Progress = Callable[[str, int, int], None]  # étape, fait, total
_SYNCTHING_TMP = re.compile(r"^(\.syncthing\..+|~syncthing~.+)\.tmp$")
ROOT_LOT = ""  # fichiers posés à la racine de la boîte d'arrivée
# Marqueur d'un dossier Syncthing : un dossier de téléphone (homelab#471) reste en place une fois vidé.
SYNC_MARKER = ".stfolder"
_LOT_MONTH = re.compile(r"^\d{4}-\d{2}( - )?")  # préfixe du nom d'un lot de l'atelier


def lot_id(name: str) -> str:
    return hashlib.sha1(f"lot:{name}".encode()).hexdigest()[:16]


@dataclass
class Pending:
    name: str
    reason: str


@dataclass
class InboxLot:
    """Un lot de la boîte d'arrivée. `name` vide = fichiers de la racine."""

    name: str
    path: Path
    ready: list[Path] = field(default_factory=list)  # fichiers à déplacer (images et non pris en charge)
    pending: list[Pending] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    subfolders: list[str] = field(default_factory=list)
    error: str | None = None  # nom de lot inutilisable

    @property
    def id(self) -> str:
        return lot_id(self.name)

    @property
    def photos(self) -> int:
        """Photos prêtes : images regroupées par nom de base (RAW + JPEG = une photo)."""
        return len({p.stem for p in self.ready if is_supported(p)})

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name or None,
            "photos": self.photos,
            "files": len(self.ready),
            "pending": [{"name": p.name, "reason": p.reason} for p in self.pending],
            "unsupported": self.unsupported,
            "subfolders": self.subfolders,
            "error": self.error,
        }


@dataclass
class Opened:
    """Un lot de l'atelier (celui d'un mois) alimenté par l'ouverture."""

    lot: str
    merged: bool  # lot déjà présent dans l'atelier
    moved: list[str] = field(default_factory=list)  # noms dans l'atelier, après renommage
    photos: int = 0
    new: dict[str, datetime] = field(default_factory=dict)  # photos nouvelles dans le lot : date, par nom de base

    def to_dict(self) -> dict:
        return {"lot": self.lot, "merged": self.merged, "moved": len(self.moved), "photos": self.photos}


@dataclass
class OpenResult:
    lots: list[Opened]  # par mois, du plus ancien au plus récent
    renamed: dict[str, str]
    checked: InboxLot  # le lot vérifié à l'ouverture : en attente, non pris en charge, sous-dossiers

    def to_dict(self) -> dict:
        c = self.checked.to_dict()
        return {
            "lots": [o.to_dict() for o in self.lots],
            "moved": sum(len(o.moved) for o in self.lots),
            "photos": sum(o.photos for o in self.lots),
            "renamed": self.renamed,
            "pending": c["pending"],  # laissés dans la boîte d'arrivée, repris à l'ouverture suivante
            "unsupported": c["unsupported"],
            "subfolders": c["subfolders"],
        }


def readable(path: Path) -> bool:
    """Image complète et lisible, sans la décoder entièrement quand c'est évitable."""
    try:
        if path.suffix.lower() not in RAW_EXTS:
            with Image.open(path) as img:
                img.draft("RGB", (256, 256))  # JPEG : décodage réduit, mais tout le flux est lu
                img.load()
            return True
        return _raw_complete(path)
    except Exception:  # tout échec de lecture = fichier à reprendre plus tard
        return False


def _raw_complete(path: Path) -> bool:
    """RAW TIFF (DNG, NEF, CR2…) : toutes les données référencées sont dans le fichier. Autres RAW : supposé complet."""
    size = path.stat().st_size
    try:
        tif = tifffile.TiffFile(path)
    except tifffile.TiffFileError:
        return path.suffix.lower() not in {".dng", ".nef", ".cr2", ".arw"}  # formats TIFF : illisible = incomplet
    with tif:
        stack = list(tif.pages)
        while stack:
            pg = stack.pop()
            for off, count in zip(pg.dataoffsets, pg.databytecounts, strict=False):
                if off + count > size:
                    return False
            if getattr(pg, "subifds", None):
                stack.extend(pg.pages)
    return True


class Inbox:
    def __init__(
        self,
        root: Path,
        atelier: Atelier,
        stable_seconds: float = STABLE_SECONDS,
        clock: Callable[[], float] = time.time,
        shots: Shots | None = None,
    ):
        self.root = root
        self.atelier = atelier
        self.stable_seconds = stable_seconds
        self.clock = clock
        self.shots = shots or Shots()
        self._lock = threading.Lock()

    @property
    def lock(self) -> threading.Lock:
        """Tenu pendant une analyse : à prendre avant de toucher aux fichiers de la boîte d'arrivée."""
        return self._lock

    # --- lots à ouvrir ---
    def lots(self, check: bool = False, min_age: float = 0) -> list[InboxLot]:
        """Lots de la boîte d'arrivée. `check` : vérifie aussi que les images sont lisibles (plus lent). `min_age` :
        un fichier plus récent (en secondes) est laissé en attente, en plus du délai de stabilité."""
        if not self.root.is_dir():
            return []
        out: list[InboxLot] = []
        root = self._lot(ROOT_LOT, self.root, check, top=True, min_age=min_age)
        if root.ready or root.pending or root.unsupported:
            out.append(root)
        for d in sorted(self.root.iterdir()):
            if d.is_dir() and not d.name.startswith("."):
                lot = self._lot(d.name, d, check, min_age=min_age)
                if (d / SYNC_MARKER).exists() and not (lot.ready or lot.pending or lot.unsupported or lot.subfolders):
                    continue  # dossier d'un téléphone (Syncthing), vide en attendant les prochains scans
                out.append(lot)
        return out

    def lot(self, lid: str, check: bool = False) -> InboxLot:
        for lot in self.lots(check):
            if lot.id == lid:
                return lot
        raise FileNotFoundError(lid)

    def _lot(self, name: str, path: Path, check: bool, top: bool = False, min_age: float = 0) -> InboxLot:
        lot = InboxLot(name, path)
        settle = max(self.stable_seconds, min_age)
        if name:
            try:
                check_photo_key(f"{name}/x")
            except ValueError:
                lot.error = "nom de lot invalide"
        now = self.clock()
        for p in sorted(path.iterdir()):
            if _SYNCTHING_TMP.match(p.name):
                lot.pending.append(Pending(p.name, "réception Syncthing en cours"))
                continue
            if p.name.startswith("."):
                continue
            if p.is_dir():
                if not top:
                    lot.subfolders.append(p.name)
                continue
            if not p.is_file():
                continue
            st = p.stat()
            age = now - max(st.st_mtime, st.st_ctime)
            if age < self.stable_seconds:
                lot.pending.append(Pending(p.name, "en cours d'écriture"))
            elif age < settle:
                lot.pending.append(Pending(p.name, "trop récent, transfert plus tard"))
            elif not is_supported(p):
                lot.unsupported.append(p.name)
                if p.suffix.lower() != ".json":
                    lot.ready.append(p)
            elif check and not readable(p):
                lot.pending.append(Pending(p.name, "image illisible ou incomplète"))
            else:
                lot.ready.append(p)
        return lot

    # --- ouverture ---
    def openable(self, lid: str) -> InboxLot:
        """Le lot, sans vérifier ses images : `FileNotFoundError` s'il n'existe plus, `ValueError` s'il n'y a rien à
        ouvrir (contrôle rapide, avant de lancer l'ouverture en tâche de fond)."""
        lot = self.lot(lid)
        if lot.error:
            raise ValueError(lot.error)
        if not lot.ready:
            raise ValueError("rien à ouvrir : fichiers en cours de réception ou illisibles")
        return lot

    def open(
        self,
        lid: str | None = None,
        progress: Progress | None = None,
        seen: Callable[[Path], None] | None = None,
        *,
        min_age: float = 0,
    ) -> OpenResult:
        """Analyse la boîte d'arrivée (`lid` : un seul de ses dossiers) : déplace les fichiers prêts dans l'atelier,
        chaque photo dans le lot de son mois de prise de vue et de son dossier ; un RAW et un JPEG de même nom d'un
        même compte forment une photo (homelab#481). `FileNotFoundError` si le dossier `lid` n'existe plus,
        `ValueError` s'il n'y a rien à ouvrir. `progress(étape, fait, total)` : `check` (images lues une à une),
        `dates` (EXIF), puis `move` (homelab#475).
        `seen(image)` : appelé pour chaque image jugée lisible, avant son déplacement. `min_age` : seuls les fichiers
        plus anciens que ce nombre de secondes partent (transfert vers l'atelier du PC GalWin, homelab#507).

        Ne crée que de nouveaux fichiers dans l'atelier et n'y modifie rien (ni `plan.json` ni JSON de photo)."""
        progress = progress or (lambda *_: None)
        with self._lock:
            if lid is None:
                lots = [lot for lot in self.lots(min_age=min_age) if lot.ready and not lot.error]
            else:
                lots = [self.openable(lid)]
            self._check(lots, lambda done, total: progress("check", done, total), seen)
            lots_ready = [lot for lot in lots if lot.ready]
            if not lots_ready:
                raise ValueError("rien à ouvrir : fichiers en cours de réception ou illisibles")
            by_dest = self._place(lots_ready, lambda done, total: progress("dates", done, total))
            opened: list[Opened] = []
            renamed: dict[str, str] = {}
            done, total = 0, sum(len(lot.ready) for lot in lots_ready)
            for name in sorted(by_dest):
                group = sorted(by_dest[name], key=lambda f: (f[0].suffix.lower() in RAW_EXTS, f[0].name))
                files = [src for src, _ in group]
                dest = self.atelier.root / name
                o = Opened(name, dest.is_dir(), photos=len({p.stem for p in files if is_supported(p)}))
                dest.mkdir(parents=True, exist_ok=True)
                before = {q.stem for q in dest.iterdir()}
                names = _plan_names(files, dest)
                for src, when in group:
                    target = names.get(src.name, src.name)
                    _move(src, dest / target)
                    o.moved.append(target)
                    stem = Path(target).stem
                    if stem not in before and is_supported(src):
                        o.new.setdefault(stem, when)  # le JPEG d'abord : sa date
                    done += 1
                    progress("move", done, total)
                renamed |= names
                self.atelier.invalidate(name)  # fichiers entrés dans l'atelier hors d'`Atelier` (homelab#479)
                opened.append(o)
            for lot in lots_ready:
                if lot.name:
                    _remove_if_empty(lot.path)
            rest = InboxLot(ROOT_LOT, self.root)
            for lot in lots:
                prefix = f"{lot.name}/" if lot.name and lid is None else ""
                rest.ready += lot.ready
                rest.pending += [Pending(prefix + p.name, p.reason) for p in lot.pending]
                rest.unsupported += [prefix + n for n in lot.unsupported]
                rest.subfolders += [prefix + n for n in lot.subfolders]
            return OpenResult(opened, renamed, rest)

    def _check(
        self,
        lots: list[InboxLot],
        progress: Callable[[int, int], None],
        seen: Callable[[Path], None] | None = None,
    ) -> None:
        """Ne laisse dans `ready` que les images lisibles ; les autres passent en attente."""
        total, done = sum(len(lot.ready) for lot in lots), 0
        for lot in lots:
            files, lot.ready = lot.ready, []
            unsupported = set(lot.unsupported)
            for p in files:
                if p.name in unsupported or readable(p):
                    lot.ready.append(p)
                    if seen and p.name not in unsupported:
                        seen(p)
                else:
                    lot.pending.append(Pending(p.name, "image illisible ou incomplète"))
                done += 1
                progress(done, total)

    def _place(
        self, lots: list[InboxLot], progress: Callable[[int, int], None]
    ) -> dict[str, list[tuple[Path, datetime]]]:
        """Lot de l'atelier de chaque fichier prêt, avec sa date de prise de vue."""
        total, done = sum(len({p.stem for p in lot.ready if is_supported(p)}) for lot in lots), 0
        items: list[tuple[str, str, list[Path], datetime]] = []  # dossier, nom de base, fichiers, date
        for lot in lots:
            count = len({p.stem for p in lot.ready if is_supported(p)})
            taken = self._taken(lot.ready, lambda d, _, base=done: progress(base + d, total))
            done += count
            by_stem: dict[str, list[Path]] = {}
            for p in lot.ready:
                by_stem.setdefault(p.stem, []).append(p)
            items += [(lot.name, stem, files, taken[stem]) for stem, files in by_stem.items()]

        here = self._atelier_photos()
        # lot déjà dans l'atelier sous une autre casse : le même dossier sous Windows, on y ajoute
        lots_here = {name.casefold(): name for name in self.atelier.lots()}
        dests: list[tuple[str, datetime] | None] = [None] * len(items)
        jpegs: dict[tuple[str, str], tuple[str, datetime]] = {}  # JPEG sans RAW de cette analyse, par compte et nom
        # Les images d'abord, puis les RAW seuls, qui les rejoignent.
        for i in sorted(range(len(items)), key=lambda i: _is_raw_only(items[i][2])):
            folder, stem, files, when = items[i]
            month = when.strftime("%Y-%m")
            dest = portable(f"{month} - {folder}" if folder else month)
            dest = lots_here.get(dest.casefold(), dest)
            account = _account(folder)
            key = (account, portable_stem(stem))
            images = [p for p in files if is_supported(p)]
            if account and images:
                raw_only = _is_raw_only(files)
                has_raw = any(p.suffix.lower() in RAW_EXTS for p in images)
                there = here.get(key)  # photo déjà dans l'atelier, à compléter
                if there and there[1] != raw_only and (raw_only or not has_raw):
                    dest = there[0]
                    del here[key]
                elif raw_only and (account, stem) in jpegs:
                    dest, when = jpegs.pop((account, stem))
                if not has_raw:
                    jpegs.setdefault((account, stem), (dest, when))
            dests[i] = (dest, when)

        out: dict[str, list[tuple[Path, datetime]]] = {}
        for (_, _, files, _), (dest, when) in zip(items, dests, strict=True):
            out.setdefault(dest, []).extend((p, when) for p in files)
        return out

    def _atelier_photos(self) -> dict[tuple[str, str], tuple[str, bool]]:
        """Photos de l'atelier à qui il manque le RAW ou le JPEG : (compte, nom) → (lot, c'est un RAW seul)."""
        out: dict[tuple[str, str], tuple[str, bool]] = {}
        for name in self.atelier.lots():
            account = _account(_LOT_MONTH.sub("", name))
            if not account:
                continue
            for e in self.atelier.photos(name):
                if (e.jpeg is None) != (e.raw_file is None):
                    out.setdefault((account, e.stem), (name, e.jpeg is None))
        return out

    def _taken(self, files: list[Path], progress: Callable[[int, int], None]) -> dict[str, datetime]:
        """Date de prise de vue par nom de base : EXIF du JPEG (ou autre image), sinon du RAW, sinon date de
        modification du fichier. Un fichier non pris en charge suit l'image de même nom, sinon sa propre date."""
        source: dict[str, Path] = {}
        for p in sorted(files, key=lambda p: (not is_supported(p), p.suffix.lower() in RAW_EXTS, p.name)):
            source.setdefault(p.stem, p)
        shots = self.shots.of_files([p for p in source.values() if is_supported(p)], progress)
        out: dict[str, datetime] = {}
        for stem, p in source.items():
            shot = shots.get(p)
            out[stem] = (shot and shot.taken) or datetime.fromtimestamp(p.stat().st_mtime)
        return out


def _account(folder: str) -> str | None:
    """Compte d'un dossier de téléphone, `<compte> - <partage>` (homelab#471) ; None pour un autre dossier."""
    account, sep, _ = folder.partition(" - ")
    return account if sep else None


def _is_raw_only(files: list[Path]) -> bool:
    images = [p for p in files if is_supported(p)]
    return bool(images) and all(p.suffix.lower() in RAW_EXTS for p in images)


def raw_pairs(lots: list[InboxLot]) -> dict[str, int]:
    """Par dossier de la boîte d'arrivée, les RAW qui rejoindront le JPEG d'un autre dossier du même compte : à ne pas
    compter comme des photos de plus."""
    stems: dict[str, dict[str, list[Path]]] = {}
    for lot in lots:
        for p in lot.ready:
            stems.setdefault(lot.name, {}).setdefault(p.stem, []).append(p)
    jpegs = {
        (_account(folder), stem)
        for folder, by_stem in stems.items()
        for stem, files in by_stem.items()
        if any(is_supported(p) and p.suffix.lower() not in RAW_EXTS for p in files)
    }
    return {
        folder: sum(_is_raw_only(files) and (_account(folder), stem) in jpegs for stem, files in by_stem.items())
        for folder, by_stem in stems.items()
        if _account(folder)
    }


def portable_stem(stem: str) -> str:
    """Nom de base d'une photo une fois dans l'atelier : celui que Windows accepte (`app.portable`)."""
    return portable(stem)


def _plan_names(files: list[Path], dest: Path) -> dict[str, str]:
    """Nouveau nom des fichiers à renommer : nom refusé par Windows, ou conflit dans `dest`. Un conflit (nom pris, à la
    casse près, ou nom de base qui ne diffère d'une photo de `dest` que par la casse) renomme toute la photo, même nom
    de base : `a.jpg` + `a.dng` → `a (2).jpg` + `a (2).dng`. Un RAW qui rejoint le JPEG de même nom n'est pas un
    conflit."""
    existing = {p.name.casefold() for p in dest.iterdir()}
    here: dict[str, str] = {}  # nom de base, à la casse près → tel qu'écrit dans `dest`
    for p in dest.iterdir():
        here.setdefault(Path(p.name).stem.casefold(), Path(p.name).stem)
    by_stem: dict[str, list[Path]] = {}
    for p in files:
        by_stem.setdefault(p.stem, []).append(p)
    chosen: set[str] = set()  # noms de base retenus pour cette fois, à la casse près

    def clash(stem: str, group: list[Path]) -> bool:
        folded = stem.casefold()
        if folded in chosen:
            return True
        if folded not in here:
            return False
        return here[folded] != stem or any(portable(stem + p.suffix).casefold() in existing for p in group)

    out: dict[str, str] = {}  # seulement les fichiers renommés
    for stem, group in by_stem.items():
        new = portable_stem(stem)
        if clash(new, group):
            n = 2
            while f"{new} ({n})".casefold() in chosen or f"{new} ({n})".casefold() in here:
                n += 1
            new = f"{new} ({n})"
        chosen.add(new.casefold())
        for p in group:
            name = portable(new + p.suffix)
            if name != p.name:
                out[p.name] = name
    return out


def _move(src: Path, dest: Path) -> None:
    """Déplace sans jamais écraser : lien dur + suppression, sinon copie vérifiée + suppression."""
    try:
        os.link(src, dest)
    except FileExistsError:
        raise
    except OSError as e:
        if e.errno not in (errno.EXDEV, errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EMLINK):
            raise
        _copy(src, dest)
    fsutil.unlink(src)


def _copy(src: Path, dest: Path) -> None:
    fo = open(dest, "xb")  # FileExistsError avant toute écriture : la cible n'est jamais touchée
    try:
        with open(src, "rb") as fi, fo:
            shutil.copyfileobj(fi, fo, 1024 * 1024)
            fo.flush()
            os.fsync(fo.fileno())
        shutil.copystat(src, dest)
        if dest.stat().st_size != src.stat().st_size:
            raise OSError(f"copie incomplète : {dest}")
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


def _remove_if_empty(path: Path) -> None:
    try:
        path.rmdir()
    except OSError:
        pass  # reste des fichiers en attente, cachés ou des sous-dossiers
