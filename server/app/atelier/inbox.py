"""Ouverture d'un lot : boîte d'arrivée → atelier.

- **Un dossier d'`inbox` qui contient des fichiers = un lot**, à toute profondeur : `2019/Noël/` donne le lot
  `2019 › Noël` (séparateur `›`, ` - ` étant celui des dossiers de téléphone `<compte> - <partage>`). Les fichiers
  posés à la racine en forment un aussi. Un dossier vidé est supprimé, ses parents vides aussi (jamais la racine).
- **Date dans le chemin** : un dossier d'année (`2019/Noël/`) ou un dernier dossier déjà nommé comme un groupe
  (`2019/2019-12-25 - Noël/`, `xx` admis) donne la date de repli des photos sans EXIF de date (scans), à la place de la
  date du fichier. Un tel dossier donne **un seul lot**, sans découpe par mois : `2019 › Noël`, ou
  `2019-12-25 - Noël` (dernier dossier nommé comme un groupe) ; son groupe de départ est proposé avec cette date et ce
  nom (`Opened.hint`, `path_hint`, `folder_lot`).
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
- **Vidéos** (`app/video.py`) : rangées comme les photos ; celle qui a le nom d'une photo la suit (photo animée).
- Fichiers non pris en charge : déplacés avec le lot et signalés. Les `.json` restent dans `inbox` (nom réservé aux
  JSON des photos). Les sous-dossiers d'un lot sont signalés et laissés en place ; les fichiers cachés sont ignorés.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import shutil
import stat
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
from ..video import complete, is_video
from .files import Atelier
from .groups import PartialDate, check_photo_key
from .shots import Shots

STABLE_SECONDS = 30
Progress = Callable[[str, int, int], None]  # étape, fait, total
_SYNCTHING_TMP = re.compile(r"^(\.syncthing\..+|~syncthing~.+)\.tmp$")
ROOT_LOT = ""  # fichiers posés à la racine de la boîte d'arrivée
PATH_SEP = " › "  # entre les dossiers d'un lot pris en profondeur : `2019 › Noël`
# Marqueur d'un dossier Syncthing : un dossier de téléphone (homelab#471) reste en place une fois vidé.
SYNC_MARKER = ".stfolder"
_LOT_MONTH = re.compile(r"^\d{4}-(\d{2}|xx)( - )?")  # préfixe du nom d'un lot de l'atelier
_YEAR = re.compile(r"^\d{4}$")  # dossier d'année dans la boîte d'arrivée : `2019/Noël/`


_GROUP_NAME = re.compile(r"^(\d{4}-(?:\d{2}|xx)(?:-(?:\d{2}|xx))?)(?: - (.+))?$")  # `2019-12-25 - Noël`, `2019-12-xx`


def _year_ok(year: int) -> bool:
    return 1800 <= year <= datetime.now().year + 1


def _named_date(part: str) -> tuple[PartialDate, str | None] | None:
    """Dossier déjà nommé comme un groupe : `2019-12-25 - Noël`, `2019-12-xx - Noël`, `2019-xx-xx`, `2019-12`."""
    m = _GROUP_NAME.match(part)
    if not m:
        return None
    try:
        day = PartialDate.parse(m.group(1))
    except ValueError:
        return None
    return (day, m.group(2).strip() or None if m.group(2) else None) if _year_ok(day.year) else None


def folder_lot(folder: str) -> str | None:
    """Lot de l'atelier d'un dossier daté par son chemin (`2019 › Noël`, `2025 › 2025-02-16 - Tableaux`) : un seul,
    sans découpe par mois ; son nom est le dernier dossier s'il est nommé comme un groupe, sinon le chemin. None pour
    un autre dossier (téléphone, sans date) : un lot par mois de prise de vue."""
    day, _, explicit = path_hint(folder)
    if day is None:
        return None
    return folder.split(PATH_SEP)[-1] if explicit else folder


def path_hint(folder: str) -> tuple[PartialDate | None, str | None, bool]:
    """Date et nom de groupe tirés du chemin d'un lot, et si la date est explicite.

    - Dernier dossier nommé comme un groupe (`2019 › 2019-12-25 - Noël`) : sa date (précision des `xx`) et son nom ;
      date explicite, proposée même si les photos ont un EXIF de date.
    - Sinon, dernier dossier d'année (`2019 › Noël`) : l'année, et le dernier dossier pour nom s'il est sous elle ;
      l'année ne sert qu'aux photos sans EXIF de date."""
    parts = folder.split(PATH_SEP) if folder else []
    if parts and (named := _named_date(parts[-1])):
        return named[0], named[1], True
    last = parts[-1] if parts else ""
    if (m := _GROUP_NAME.match(last)) and m.group(2):  # date impossible (`2019-02-30 - Noël`) : le nom seul
        last = m.group(2).strip()
    for i in range(len(parts) - 1, -1, -1):
        if _YEAR.match(parts[i]) and _year_ok(int(parts[i])):
            label = last if i < len(parts) - 1 else None
            return PartialDate(year=int(parts[i])), label, False
    return None, None, False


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
        return len({p.stem for p in self.ready if _is_media(p)})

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
class Waiting:
    """Ce qui attend dans la boîte d'arrivée, en nombres (homelab#514). `last_at` : arrivée du plus récent fichier de
    `waiting`, en secondes ; None s'il n'y en a pas."""

    receiving: int = 0  # en cours de réception, ou arrivés depuis moins que le délai de stabilité
    waiting: int = 0
    unreadable: int = 0  # images illisibles ou incomplètes à la dernière analyse : elles ne partiront pas en l'état
    last_at: float | None = None


@dataclass
class Hint:
    """Groupe proposé pour un nouveau lot venu d'un chemin daté (`2019/Noël/`, `2019/2019-12-25 - Noël/`) : date
    (celle d'un dossier nommé comme un groupe, ou l'année si aucune photo n'a d'EXIF de date) et nom."""

    date: PartialDate | None = None
    label: str | None = None


@dataclass
class Opened:
    """Un lot de l'atelier (celui d'un mois) alimenté par l'ouverture."""

    lot: str
    merged: bool  # lot déjà présent dans l'atelier
    moved: list[str] = field(default_factory=list)  # noms dans l'atelier, après renommage
    photos: int = 0
    new: dict[str, datetime] = field(default_factory=dict)  # photos nouvelles dans le lot : date, par nom de base
    hint: Hint | None = None  # groupe proposé, d'après le chemin dans la boîte d'arrivée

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


def _is_media(path: Path) -> bool:
    return is_supported(path) or is_video(path)


def _unreadable(path: Path) -> str:
    return "vidéo incomplète" if is_video(path) else "image illisible ou incomplète"


def readable(path: Path) -> bool:
    """Image ou vidéo complète et lisible, sans la décoder entièrement quand c'est évitable."""
    try:
        if is_video(path):
            return complete(path)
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
        self._unreadable: dict[Path, tuple[int, int]] = {}  # images refusées par `_check` : taille et date d'alors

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
        out += self._lots_below(self.root, (), check, min_age)
        return out

    def waiting(self) -> Waiting:
        """Nombre de fichiers en réception, en attente et illisibles. Lecture rapide, sans ouvrir les images ni prendre
        le verrou : un fichier déplacé pendant la lecture n'est pas compté."""
        out = Waiting()
        for lot in self.lots():
            if lot.error:  # jamais transféré
                continue
            out.receiving += sum(not p.name.lower().endswith(".json") for p in lot.pending)  # un JSON ne part jamais
            for p in lot.ready:
                try:
                    st = p.stat()
                except FileNotFoundError:
                    continue
                if self._unreadable.get(p) == (st.st_size, st.st_mtime_ns):
                    out.unreadable += 1
                    continue
                out.waiting += 1
                out.last_at = max(out.last_at or 0, st.st_mtime, st.st_ctime)
        return out

    def _lots_below(self, folder: Path, parents: tuple[str, ...], check: bool, min_age: float) -> list[InboxLot]:
        """Les lots des dossiers sous `folder`, à toute profondeur, dans l'ordre des noms. Un dossier de premier niveau
        est toujours montré (sauf un dossier de téléphone vide) ; plus bas, seulement s'il contient des fichiers."""
        out: list[InboxLot] = []
        for d in sorted(folder.iterdir()):
            if not d.is_dir() or d.name.startswith("."):
                continue
            parts = (*parents, d.name)
            lot = self._lot(PATH_SEP.join(parts), d, check, min_age=min_age)
            below = self._lots_below(d, parts, check, min_age)
            lot.subfolders = [n for n in lot.subfolders if not _covered(lot.name + PATH_SEP + n, below)]
            has_files = bool(lot.ready or lot.pending or lot.unsupported)
            if parents:
                show = has_files
            elif (d / SYNC_MARKER).exists():
                show = has_files or bool(lot.subfolders)  # dossier d'un téléphone (Syncthing), vide entre deux envois
            else:
                show = has_files or not below
            if show:
                out.append(lot)
            out += below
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
                    lot.subfolders.append(p.name)  # retiré par `_lots_below` s'il forme lui-même un lot
                continue
            try:
                st = p.stat()
            except FileNotFoundError:  # déplacé entre-temps par un transfert
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            age = now - max(st.st_mtime, st.st_ctime)
            if age < self.stable_seconds:
                lot.pending.append(Pending(p.name, "en cours d'écriture"))
            elif age < settle:
                lot.pending.append(Pending(p.name, "trop récent, transfert plus tard"))
            elif not _is_media(p):
                lot.unsupported.append(p.name)
                if p.suffix.lower() != ".json":
                    lot.ready.append(p)
            elif check and not readable(p):
                lot.pending.append(Pending(p.name, _unreadable(p)))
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
            by_dest, hints = self._place(lots_ready, lambda done, total: progress("dates", done, total))
            opened: list[Opened] = []
            renamed: dict[str, str] = {}
            done, total = 0, sum(len(lot.ready) for lot in lots_ready)
            for name in sorted(by_dest):
                group = sorted(by_dest[name], key=lambda f: _source_rank(f[0]))
                files = [src for src, _ in group]
                dest = self.atelier.root / name
                o = Opened(name, dest.is_dir(), photos=len({p.stem for p in files if _is_media(p)}))
                o.hint = hints.get(name)
                dest.mkdir(parents=True, exist_ok=True)
                before = {q.stem for q in dest.iterdir()}
                names = _plan_names(files, dest)
                for src, when in group:
                    target = names.get(src.name, src.name)
                    _move(src, dest / target)
                    o.moved.append(target)
                    stem = Path(target).stem
                    if stem not in before and _is_media(src):
                        o.new.setdefault(stem, when)  # le JPEG d'abord : sa date
                    done += 1
                    progress("move", done, total)
                renamed |= names
                self.atelier.invalidate(name)  # fichiers entrés dans l'atelier hors d'`Atelier` (homelab#479)
                opened.append(o)
            for lot in lots_ready:
                if lot.name:
                    _remove_if_empty(lot.path)
                    for parent in lot.path.parents:  # `2019/` une fois `2019/Noël/` vidé ; jamais la racine
                        if parent == self.root or self.root not in parent.parents:
                            break
                        _remove_if_empty(parent)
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
        refused = {p: seen_as for p, seen_as in self._unreadable.items() if p.exists()}
        for lot in lots:
            files, lot.ready = lot.ready, []
            unsupported = set(lot.unsupported)
            for p in files:
                if p.name in unsupported or readable(p):
                    refused.pop(p, None)
                    lot.ready.append(p)
                    if seen and p.name not in unsupported:
                        seen(p)
                else:
                    if p.exists():
                        st = p.stat()
                        refused[p] = (st.st_size, st.st_mtime_ns)
                    lot.pending.append(Pending(p.name, _unreadable(p)))
                done += 1
                progress(done, total)
        self._unreadable = refused

    def _place(
        self, lots: list[InboxLot], progress: Callable[[int, int], None]
    ) -> tuple[dict[str, list[tuple[Path, datetime]]], dict[str, Hint]]:
        """Lot de l'atelier de chaque fichier prêt, avec sa date de prise de vue ; groupe proposé par lot de l'atelier
        (chemin daté, `Hint`)."""
        total, done = sum(len({p.stem for p in lot.ready if _is_media(p)}) for lot in lots), 0
        items: list[tuple[str, str, list[Path], datetime]] = []  # dossier, nom de base, fichiers, date
        undated: dict[tuple[str, str], PartialDate] = {}  # (dossier, nom de base) → date reprise du chemin
        for lot in lots:
            count = len({p.stem for p in lot.ready if _is_media(p)})
            day, _, _ = path_hint(lot.name)
            taken = self._taken(lot.ready, lambda d, _, base=done: progress(base + d, total), day=day)
            done += count
            by_stem: dict[str, list[Path]] = {}
            for p in lot.ready:
                by_stem.setdefault(p.stem, []).append(p)
            items += [(lot.name, stem, files, taken[stem][0]) for stem, files in by_stem.items()]
            undated |= {(lot.name, stem): day for stem in by_stem if taken[stem][1] and day}

        here = self._atelier_photos()
        # lot déjà dans l'atelier sous une autre casse : le même dossier sous Windows, on y ajoute
        lots_here = {name.casefold(): name for name in self.atelier.lots()}
        dests: list[tuple[str, datetime] | None] = [None] * len(items)
        jpegs: dict[tuple[str, str], tuple[str, datetime]] = {}  # JPEG sans RAW de cette analyse, par compte et nom
        # Les images d'abord, puis les RAW seuls, qui les rejoignent.
        for i in sorted(range(len(items)), key=lambda i: _is_raw_only(items[i][2])):
            folder, stem, files, when = items[i]
            month = when.strftime("%Y-%m")
            fixed = folder_lot(folder)  # dossier rangé à la main, daté : un lot, pas de découpe par mois
            dest = portable(fixed or (f"{month} - {folder}" if folder else month))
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
        hints: dict[str, Hint] = {}
        dated: set[str] = set()  # lots de l'atelier où une photo a une vraie date : pas d'année imposée au groupe
        for (folder, stem, files, _), (dest, when) in zip(items, dests, strict=True):
            out.setdefault(dest, []).extend((p, when) for p in files)
            day, label, explicit = path_hint(folder)
            if day or label:
                h = hints.setdefault(dest, Hint(day, label))
                if not explicit and (folder, stem) not in undated:
                    dated.add(dest)
                h.label = h.label or label
        for dest in dated & hints.keys():
            hints[dest].date = None
        return out, {d: h for d, h in hints.items() if h.date or h.label}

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

    def _taken(
        self, files: list[Path], progress: Callable[[int, int], None], day: PartialDate | None = None
    ) -> dict[str, tuple[datetime, bool]]:
        """Date de prise de vue par nom de base, et si elle vient du chemin : EXIF du JPEG (ou autre image), sinon du
        RAW, sinon `day` (date du chemin, 1er du mois ou de l'année si inconnu), sinon date de modification du fichier.
        Un fichier non pris en charge suit l'image de même nom, sinon sa propre date."""
        source: dict[str, Path] = {}
        for p in sorted(files, key=_source_rank):
            source.setdefault(p.stem, p)
        shots = self.shots.of_files([p for p in source.values() if _is_media(p)], progress)
        out: dict[str, tuple[datetime, bool]] = {}
        for stem, p in source.items():
            shot = shots.get(p)
            if shot and shot.taken:
                out[stem] = (shot.taken, False)
            elif day is not None:
                out[stem] = (datetime(day.year, day.month or 1, day.day or 1), True)
            else:
                out[stem] = (datetime.fromtimestamp(p.stat().st_mtime), False)
        return out


def _source_rank(p: Path) -> tuple[bool, bool, bool, str]:
    """D'où lire la date d'une photo, le meilleur fichier d'abord : image, RAW, vidéo, autre."""
    return not _is_media(p), is_video(p), p.suffix.lower() in RAW_EXTS, p.name


def _covered(name: str, below: list[InboxLot]) -> bool:
    """Le dossier `name` forme un lot, ou en contient un : il n'est pas signalé comme sous-dossier laissé en place."""
    return any(b.name == name or b.name.startswith(name + PATH_SEP) for b in below)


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
    conflit. `dest` peut ne pas exister encore."""
    present = list(dest.iterdir()) if dest.is_dir() else []
    existing = {p.name.casefold() for p in present}
    here: dict[str, str] = {}  # nom de base, à la casse près → tel qu'écrit dans `dest`
    for p in present:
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
