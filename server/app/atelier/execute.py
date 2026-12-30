"""Exécution du plan : chaque groupe devient un dossier de la bibliothèque.

Pour chaque photo vérifiée d'un groupe, dans l'ordre du groupe :

1. **rendu** du JPEG final depuis l'image source (JPEG, ou RAW développé) : recadrage (coins dans le repère de
   l'original), rotation, noir et blanc ;
2. **métadonnées** : selon l'option EXIF de la photo (`values.exif_mode`, « effacé » si rien n'a été choisi), l'EXIF
   d'origine est gardé, ou tout est effacé (`-all=`) ; puis date (précision tirée des `xx`), lieu, description et tags
   sont écrits, avec la référence à l'original (`Reference`, homelab#521), et le fichier est **relu**
   (`writer.Change.verify`) ;
3. fichier mis en place **sans jamais écraser** : `<YYYY>/<YYYY-MM-DD - Label>/<YYYY-MM-DD - Label> - 001.jpg`, la
   numérotation continue après le plus grand numéro déjà présent dans le dossier ;
4. **index** mis à jour directement (comme le ferait un scan), miniatures comprises ;
   Une **vidéo** n'est ni rendue ni modifiée : son fichier est **déplacé** dans la bibliothèque, qui en a alors le seul
   exemplaire (rien ne part à l'archive), et ses métadonnées sont écrites dans un XMP annexe (`move_video`) ;
5. **archive** : images d'origine (RAW compris) et JSON déplacés dans `archive/<lot>/<exécution>/`, photo retirée du
   plan ; `<exécution>` est la date et l'heure du lancement, `AAAA-MM-JJ HHhMMmSS` (homelab#507 : jamais deux fois le
   même nom d'une exécution à l'autre, même quand GalWin a déjà envoyé, puis retiré du PC, l'archive précédente).

Un groupe sans nom ou sans année n'est pas exporté (`blockers`). Sa date peut être héritée de sa première photo : elle
est alors inscrite dans le plan avant l'export, pour que les photos restées dans l'atelier gardent le même dossier.

Une photo en échec aux étapes 1 à 3 reste dans l'atelier et dans son groupe, original en place. Après les groupes, les
photos écartées des lots sans photo à vérifier sont archivées, et un lot vidé de ses photos est retiré de l'atelier.
Une seule exécution à la fois, jamais pendant un scan ni une écriture dans la bibliothèque (`writer.write_lock`).
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import tempfile
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from PIL import Image, ImageOps
from sqlalchemy import select

from .. import fsutil
from ..db import Database
from ..db.models import Photo, TagCategory
from ..images import add_missing_jpeg_end, is_supported, load_image_ex, orientation_for, rotate_image, warp_quad
from ..library import thumbs
from ..library.exiftool import ExifTool
from ..library.scanner import Entry, Scanner, merge_sidecar
from ..library.writer import UNSET, Change, WriteError, write_lock
from ..service import photo_id as library_photo_id
from ..video import alone, is_video
from .files import Atelier, InvalidFile, PhotoEntry, PhotoState
from .groups import Geo, Group, PartialDate, PhotoTag, Plan, merge_tags
from .inbox import _move, _plan_names, _remove_if_empty
from .previews import Previews
from .shots import Shot, Shots, source_of
from .values import GroupDate, exif_mode, group_dates, resolve

if TYPE_CHECKING:
    from ..people.atelier import AtelierPeople

log = logging.getLogger("galadriel.atelier")

JPEG_QUALITY = 95


class ExportError(RuntimeError):
    pass


# --- préparation (récapitulatif) --------------------------------------------------------------------------------------


@dataclass
class Item:
    """Une photo à exporter et ce qui sera écrit."""

    entry: PhotoEntry
    date: PartialDate
    place: str | None
    tags: list[PhotoTag]  # ceux du groupe, puis ceux de la photo
    geo: Geo | None  # coordonnées du lieu retenu
    change: Change
    keep_exif: bool = False  # EXIF d'origine gardé
    shot: Shot = field(default_factory=Shot)  # prise de vue lue dans l'EXIF de la source
    people: list[str] = field(default_factory=list)  # personnes confirmées sur ses visages

    @property
    def ext(self) -> str:
        return self.entry.source_file.suffix.lower() if self.entry.is_video else ".jpg"

    @property
    def copies(self) -> bool:
        """Export sans ré-encodage : EXIF gardé, JPEG ni recadré ni en noir et blanc (la rotation et le miroir
        passent par l'orientation EXIF)."""
        d = self.entry.data
        src = self.entry.source_file
        if self.entry.is_video:
            return True
        return self.keep_exif and src.suffix.lower() in (".jpg", ".jpeg") and d.corners is None and not d.bw


@dataclass
class Prepared:
    group: Group  # avec sa date effective
    items: list[Item]
    skipped: list[dict]  # photos du groupe laissées dans l'atelier, et pourquoi
    first: int  # premier numéro de fichier
    exists: bool  # dossier déjà présent dans la bibliothèque
    blocked: list[str] = field(default_factory=list)  # ce qui empêche tout export du groupe

    def file_name(self, i: int) -> str:
        return self.group.file_name(self.first + i, self.items[i].ext, last=self.first + len(self.items) - 1)


def next_rank(folder: Path, name: str) -> int:
    """Numéro suivant le plus grand `<name> - NNN.*` présent dans `folder` (1 si aucun)."""
    pattern = re.compile(rf"^{re.escape(name)} - (\d+)\.[^.]+$", re.IGNORECASE)
    try:
        names = os.listdir(folder)
    except (FileNotFoundError, NotADirectoryError):
        return 1
    return max((int(m.group(1)) for n in names if (m := pattern.match(n))), default=0) + 1


def blockers(plan: Plan, dates: dict[str, GroupDate]) -> dict[str, list[str]]:
    """Ce qui empêche l'export de chaque groupe : options jamais choisies (l'EXIF serait effacé sans l'avoir demandé),
    nom ou date manquants, dossier visé aussi par un autre groupe (un groupe vide n'exporte rien : il ne gêne pas)."""
    out: dict[str, list[str]] = {g.id: [] for g in plan.groups}
    folders: dict[str, list[Group]] = {}
    for g in plan.groups:
        g = g.dated(dates[g.id].date)
        if not g.options:
            out[g.id].append("options de retouche à choisir (étape Retoucher)")
        if not g.label:
            out[g.id].append("nom manquant")
        if not g.date:
            out[g.id].append("date manquante (l'année au moins)")
        if g.complete and g.photos:
            folders.setdefault(g.path.as_posix().casefold(), []).append(g)
    for same in folders.values():
        if len(same) > 1:
            for g in same:
                lots = ", ".join(sorted({lot for x in same if x.id != g.id for lot in x.lots}))
                out[g.id].append(
                    f"un autre groupe (lot {lots}) vise le même dossier : changez un nom ou une date, ou réunissez-les"
                )
    return out


def change_for(
    entry: PhotoEntry, group: Group, shot: Shot | None = None, people: Sequence[str] = ()
) -> tuple[PartialDate, str | None, list[PhotoTag], Geo | None, Change]:
    """Date, lieu, tags (du groupe puis de la photo), coordonnées et métadonnées à écrire ; `WriteError` si un tag ou un
    texte est refusé.

    `group` : avec sa date effective. `shot` : prise de vue d'une photo dont l'EXIF est gardé : sa date et heure et son
    GPS ne sont remplacés que par une saisie sur la photo ou si l'option du groupe le demande (`values.resolve`).
    """
    d = entry.data
    v = resolve(d, group)
    tags = merge_tags(v.tags, [PhotoTag(name=n, category=TagCategory.PERSON) for n in people])
    assert v.date is not None  # un groupe sans date n'est pas exporté
    # vidéo : l'heure lue ici, en heure locale, va aussi dans l'annexe (le fichier ne porte que l'heure UTC)
    kept = f"{shot.taken:%Y-%m-%d %H:%M:%S}" if entry.is_video and shot and shot.taken else UNSET
    change = Change(
        add=[(t.category, t.name) for t in tags],
        date=kept if v.keeps_date(shot) else v.date.iso,
        place=v.place if v.place else UNSET,
        description=d.description if d.description else UNSET,
        gps=(v.geo.lat, v.geo.lon) if v.geo and not v.keeps_gps(shot) else UNSET,
    ).normalized()
    return v.date, v.place, tags, v.geo, change


def prepare(
    group: Group,
    index: dict[str, PhotoEntry],
    library: Path,
    kept_exif: dict[str, Shot],
    blocked: list[str],
    names: dict[str, list[str]] | None = None,
) -> Prepared:
    """`group` : avec sa date effective ; `kept_exif` : prise de vue des photos dont l'EXIF est gardé, par identifiant ;
    `blocked` : ce qui empêche l'export du groupe (`blockers`) ; `names` : personnes confirmées sur les photos, par
    identifiant."""
    if blocked:
        return Prepared(group, [], [], 1, False, blocked)
    items: list[Item] = []
    skipped: list[dict] = []
    for key in group.photos:
        e = index.get(key)
        if e is None:
            skipped.append({"id": None, "name": key.split("/", 1)[1], "reason": "absente de l'atelier"})
            continue
        if e.error:
            skipped.append({"id": e.id, "name": e.stem, "reason": f"JSON illisible : {e.error}"})
            continue
        if e.data.state != PhotoState.CHECKED:
            skipped.append({"id": e.id, "name": e.stem, "reason": "à vérifier"})
            continue
        shot = kept_exif.get(e.id)
        try:
            when, place, tags, geo, change = change_for(e, group, shot, people := (names or {}).get(e.id, []))
        except WriteError as err:
            skipped.append({"id": e.id, "name": e.stem, "reason": str(err)})
            continue
        items.append(Item(e, when, place, tags, geo, change, shot is not None, shot or Shot(), people))
    folder = library / group.path
    first = next_rank(folder, group.name)
    return Prepared(group, items, skipped, first, folder.is_dir())


def is_ready(group: Group, index: dict[str, PhotoEntry]) -> bool:
    """Au moins une photo, et toutes ses photos présentes vérifiées (il reste à voir `blockers`)."""
    present = [index[k] for k in group.photos if k in index]
    return bool(present) and all(e.data.state == PhotoState.CHECKED and not e.error for e in present)


def discarded_to_archive(atelier: Atelier) -> dict[str, list[PhotoEntry]]:
    """Photos écartées à archiver : celles des lots qui n'ont plus de photo à vérifier."""
    out: dict[str, list[PhotoEntry]] = {}
    for lot in atelier.lots():
        try:
            photos = atelier.photos(lot)
        except (ValueError, FileNotFoundError):
            continue
        if any(e.data.state == PhotoState.TODO and not e.error for e in photos):
            continue
        gone = [e for e in photos if e.data.state == PhotoState.DISCARDED and not e.error]
        if gone:
            out[lot] = gone
    return out


# --- une photo ------------------------------------------------------------------------------------------------------


def render(entry: PhotoEntry) -> Image.Image:
    """Image finale : source (JPEG, ou RAW développé), recadrage, rotation, miroir, noir et blanc."""
    img, source = load_image_ex(entry.source_file, entry.data.raw)
    if source == "preview":
        raise ExportError("RAW non développable (seul son aperçu intégré est lisible)")
    d = entry.data
    if d.corners:
        img = warp_quad(img, d.corners)
    img = rotate_image(img, d.rotate)
    if d.flip:
        img = ImageOps.mirror(img)
    if d.bw:
        img = img.convert("L")  # luminance, comme le filtre `grayscale` de l'aperçu
    return img


def place_file(tmp: Path, dest: Path) -> None:
    """Met `tmp` en place sous le nom `dest` sans jamais écraser (`FileExistsError` si le nom est pris)."""
    try:
        os.link(tmp, dest)
    except FileExistsError:
        raise
    except OSError:  # système de fichiers sans liens durs
        if dest.exists():
            raise FileExistsError(dest) from None
        fsutil.rename(tmp, dest)
        return
    fsutil.unlink(tmp)


@dataclass(frozen=True)
class Reference:
    """Original d'une photo exportée, écrit dans son XMP (`xmpMM:DerivedFrom`, homelab#521) : image développée (JPEG ou
    RAW), par son chemin relatif à l'archive (`<lot>/<exécution>/<nom>`) et son empreinte."""

    path: str
    sha256: str

    @property
    def document_id(self) -> str:
        return f"sha256:{self.sha256}"

    def args(self) -> list[str]:
        """La structure entière est remplacée : rien ne reste d'une référence écrite par un autre logiciel."""
        path = re.sub(r"([\[\]{}|,])", r"|\1", self.path)  # séparateurs des structures d'exiftool
        return [f"-XMP-xmpMM:DerivedFrom={{DocumentID={self.document_id},FilePath={path}}}"]

    def verify(self, meta: dict) -> str | None:
        got = (str(meta.get("XMP:DerivedFromFilePath")), meta.get("XMP:DerivedFromDocumentID"))
        return None if got == (self.path, self.document_id) else "référence à l'original non écrite"


def reference_for(entry: PhotoEntry, stamp: str, names: dict[str, str]) -> Reference:
    """`names` : fichiers renommés dans l'archive (`archive_names`)."""
    src = entry.source_file
    with open(src, "rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    return Reference(f"{entry.lot}/{stamp}/{names.get(src.name, src.name)}", sha)


def copy_jpeg(src: Path, dest: Path) -> None:
    """Copie telle quelle ; un JPEG entier mais sans marqueur de fin le reçoit dans la copie (exiftool l'exige)."""
    fixed = add_missing_jpeg_end(src.read_bytes())
    if fixed is None:
        shutil.copyfile(src, dest)
        return
    try:
        with Image.open(src) as img:
            img.load()
    except OSError as err:
        raise ExportError("JPEG incomplet : la fin de l'image manque") from err
    dest.write_bytes(fixed)


def write_photo(item: Item, dest: Path, et: ExifTool, ref: Reference) -> dict:
    """Fichier final, métadonnées (relues) et mise en place de `dest` ; rend les métadonnées relues.

    EXIF effacé : image rendue, puis seules les métadonnées saisies. EXIF gardé : JPEG ni recadré ni en noir et blanc,
    le fichier est copié tel quel (rotation par l'orientation EXIF) ; sinon l'image est rendue puis l'EXIF d'origine lui
    est recopié (orientation remise à 1).
    """
    fd, name = tempfile.mkstemp(dir=dest.parent, prefix=".galadriel-", suffix=".jpg")
    os.close(fd)
    tmp = Path(name)
    try:
        d = item.entry.data
        written = [*item.change.args(in_file=True), *ref.args()]
        if item.copies:
            copy_jpeg(item.entry.source_file, tmp)
            exif = []
            if d.rotate or d.flip:
                exif = [f"-Orientation#={orientation_for(item.shot.orientation, d.rotate, d.flip)}"]
            et.run(["-overwrite_original", *written, *exif, str(tmp)])
        else:
            render(item.entry).save(tmp, "JPEG", quality=JPEG_QUALITY, subsampling=0)
            if item.keep_exif:
                keep = [
                    "-tagsFromFile",
                    str(source_of(item.entry)),
                    "-EXIF:all",
                    "-GPS:all",
                    "-IFD1:all=",
                    "-Orientation#=1",
                    "-ExifImageWidth=",
                    "-ExifImageHeight=",
                ]
                et.run(["-overwrite_original", *keep, *written, str(tmp)])
            else:
                et.run(["-overwrite_original", "-all=", *written, str(tmp)])
        meta = et.read([tmp])[0]
        if not meta:
            raise ExportError("métadonnées illisibles après écriture")
        if err := item.change.verify(meta) or ref.verify(meta):
            raise ExportError(err)
        place_file(tmp, dest)
        return meta
    finally:
        tmp.unlink(missing_ok=True)


def move_video(item: Item, dest: Path, et: ExifTool) -> tuple[dict, Path | None]:
    """Déplace la vidéo dans la bibliothèque, à côté de son XMP annexe, écrit et relu d'abord ; rend ses métadonnées et
    l'annexe. En échec, la vidéo est toujours dans l'atelier et rien ne reste dans la bibliothèque."""
    src, side = item.entry.source_file, dest.with_suffix(".xmp")
    meta = et.read([src])[0]
    if item.change.empty():
        _move(src, dest)
        return meta, None
    tmp = dest.parent / f".galadriel-{dest.stem}.xmp"
    tmp.unlink(missing_ok=True)
    try:
        et.run(["-o", str(tmp), *item.change.args(in_file=False)])
        meta = merge_sidecar(meta, et.read([tmp])[0] if tmp.is_file() else {})
        if err := item.change.verify(meta):
            raise ExportError(err)
        place_file(tmp, side)
    finally:
        tmp.unlink(missing_ok=True)
    try:
        _move(src, dest)
    except BaseException:
        if src.exists():
            side.unlink(missing_ok=True)
        raise
    return meta, side


def run_stamp(at: datetime | None = None) -> str:
    """Nom du dossier d'une exécution dans l'archive : `AAAA-MM-JJ HHhMMmSS`, heure locale, portable sous Windows."""
    return (at or datetime.now()).strftime("%Y-%m-%d %Hh%Mm%S")


def archive_files(files: list[Path], dest: Path, renamed: dict[str, str] | None = None) -> None:
    """Déplace `files` dans `dest` sans écraser (nom de base changé en cas de conflit, comme à l'ouverture).
    `renamed` : noms déjà choisis (`archive_names`).

    Le dossier est recréé s'il disparaît entre-temps : en mode `remote`, GalWin retire de l'archive les dossiers qu'il
    a vidés (homelab#507)."""
    dest.mkdir(parents=True, exist_ok=True)
    if renamed is None:
        renamed = _plan_names(files, dest)
    for f in files:
        target = dest / renamed.get(f.name, f.name)
        try:
            _move(f, target)
        except FileNotFoundError:
            if not f.exists():
                raise
            dest.mkdir(parents=True, exist_ok=True)
            _move(f, target)


def _photo_files(entry: PhotoEntry) -> list[Path]:
    """Ce qui part à l'archive : images et JSON, sans la vidéo déjà passée dans la bibliothèque."""
    images = [p for p in entry.images if not entry.is_video or p.exists()]
    if not entry.is_video:  # la vidéo d'une photo animée part avec elle : restée seule, elle passerait pour une vidéo
        stem = entry.stem.casefold()
        images += sorted(p for p in entry.images[0].parent.iterdir() if is_video(p) and p.stem.casefold() == stem)
    return images + ([entry.json_path] if entry.json_path.is_file() else [])


def archive_names(entry: PhotoEntry, archive: Path, stamp: str) -> dict[str, str]:
    """Fichiers de la photo à renommer dans l'archive. Choisis avant l'export, qui écrit le nom final dans le XMP, puis
    imposés à `archive_photo` : GalWin peut retirer des fichiers de l'archive entre les deux (mode `remote`)."""
    return _plan_names(_photo_files(entry), archive / entry.lot / stamp)


def archive_photo(entry: PhotoEntry, archive: Path, stamp: str, names: dict[str, str] | None = None) -> None:
    archive_files(_photo_files(entry), archive / entry.lot / stamp, names)


# --- exécution ------------------------------------------------------------------------------------------------------


@dataclass
class GroupResult:
    id: str
    name: str
    path: str
    total: int
    exported: list[dict] = field(default_factory=list)  # {id, name, file}
    failed: list[dict] = field(default_factory=list)  # {id, name, error}


@dataclass
class RunStatus:
    finished_at: str | None = None
    total: int = 0
    done: int = 0
    current: str | None = None
    groups: list[GroupResult] = field(default_factory=list)
    discarded: int = 0  # écartées archivées
    stamp: str = field(default_factory=run_stamp)  # dossier de l'exécution dans l'archive
    lots_removed: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None

    def warn(self, msg: str) -> None:
        log.warning(msg)
        if len(self.warnings) < 100:
            self.warnings.append(msg)


class Busy(Exception):
    """Une exécution, un scan ou une écriture est déjà en cours."""


class PlanRun:
    """Exécution du plan en tâche de fond : une à la fois, progression consultable."""

    def __init__(
        self,
        atelier: Atelier,
        db: Database,
        library: Path,
        archive: Path,
        thumbs_root: Path,
        previews: Previews | None = None,
        exiftool: str = "exiftool",
        shots: Shots | None = None,
    ):
        self.atelier = atelier
        self.shots = shots or Shots(exiftool)
        self.db = db
        self.library = library
        self.write_lock = write_lock(library)  # pas pendant un scan ni une écriture dans cette bibliothèque
        self.archive = archive
        self.thumbs_root = thumbs_root
        self.previews = previews
        self.exiftool = exiftool
        self.people: AtelierPeople | None = None  # personnes sur les photos : moteur local de GalWin seulement
        self.after: Callable[[], None] | None = None  # appelé après une exécution (empreintes des photos exportées)
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._status: RunStatus | None = None

    # --- récapitulatif ---
    def index(self) -> dict[str, PhotoEntry]:
        out: dict[str, PhotoEntry] = {}
        for lot in self.atelier.lots():
            try:
                out.update((e.key, e) for e in self.atelier.photos(lot))
            except (ValueError, FileNotFoundError):
                continue
        return out

    def select(self, plan: Plan, group_ids: list[str] | None, ready: set[str]) -> list[Group]:
        """Groupes demandés (dans l'ordre des noms) ; `None` = tous les groupes prêts ; `KeyError` si inconnu."""
        if group_ids is None:
            groups = [g for g in plan.groups if g.id in ready]
        else:
            groups = []
            for gid in dict.fromkeys(group_ids):
                g = plan.group(gid)
                if g is None:
                    raise KeyError(gid)
                groups.append(g)
        return groups

    def preview(self, group_ids: list[str] | None) -> tuple[list[Prepared], dict[str, list[PhotoEntry]], list[str]]:
        """Ce que ferait l'exécution : groupes préparés, écartées archivées, identifiants des groupes prêts."""
        plan = self.atelier.settled_plan()  # InvalidFile si illisible
        index = self.index()
        dates = group_dates(plan.groups, index, self.shots)
        blocked = blockers(plan, dates)
        ready = [g.id for g in plan.groups if not blocked[g.id] and is_ready(g, index)]
        groups = [g.dated(dates[g.id].date) for g in self.select(plan, group_ids, set(ready))]
        groups.sort(key=lambda g: g.name.casefold())
        wanted = [index[k] for g in groups for k in g.photos if k in index]
        shots = self.shots.get([e for e in wanted if exif_mode(plan, e) == "keep"])
        names = self.people.names(wanted) if self.people else {}
        prepared = [prepare(g, index, self.library, shots, blocked[g.id], names) for g in groups]
        return prepared, discarded_to_archive(self.atelier), ready

    # --- archivage d'un lot ---
    def archive_lot(self, lot: str) -> tuple[int, list[str]]:
        """Archive tout le lot sans l'exporter, quel que soit l'état des photos : originaux et JSON partent à
        l'archive, les photos quittent leurs groupes et le lot vidé est retiré. Rend le nombre de photos archivées
        et les avertissements. `Busy`, `InvalidFile` (plan illisible)."""
        with self._lock:
            if self.running:
                raise Busy("une exécution du plan est en cours")
            if not self.write_lock.acquire(blocking=False):
                raise Busy("un scan ou une écriture dans la bibliothèque est en cours")
        try:
            plan = self.atelier.read_plan()  # illisible : rien n'est déplacé
            entries = self.atelier.photos(lot)
            keys = {e.key for e in entries}
            groups = [g.id for g in plan.groups if keys.intersection(g.photos)]
            status = RunStatus()
            archived = 0
            for e in entries:
                try:
                    archive_photo(e, self.archive, status.stamp)
                except OSError as err:
                    status.warn(f"{e.key} : non archivée ({err})")
                    continue
                if self.previews:
                    self.previews.drop(e.id)
                self._remove_from_plan(e.key, status)
                archived += 1
            self.atelier.invalidate()
            for gid in groups:
                self._drop_group_if_done(gid, status)
            self._remove_lot_if_empty(lot, status)
            return archived, status.warnings
        finally:
            self.atelier.invalidate()
            self.write_lock.release()

    # --- tâche de fond ---
    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, group_ids: list[str] | None) -> RunStatus:
        """Lance l'exécution. `Busy`, `KeyError` (groupe inconnu), `InvalidFile` (plan illisible),
        `ValueError` (rien à faire)."""
        with self._lock:
            if self.running:
                raise Busy("une exécution du plan est déjà en cours")
            prepared, discarded, _ = self.preview(group_ids)
            total = sum(len(p.items) for p in prepared)
            if stuck := next((p for p in prepared if p.blocked), None):
                raise ValueError(f"« {stuck.group.name} » ne peut pas être exporté : {', '.join(stuck.blocked)}")
            if total == 0 and not discarded:
                raise ValueError("rien à exporter : aucune photo vérifiée dans les groupes choisis")
            if not self.write_lock.acquire(blocking=False):
                raise Busy("un scan ou une écriture dans la bibliothèque est en cours")
            status = RunStatus(total=total)
            status.groups = [
                GroupResult(p.group.id, p.group.name, p.group.path.as_posix(), len(p.items)) for p in prepared
            ]
            self._status = status
            try:
                self._thread = threading.Thread(
                    target=self._run, args=(prepared, status), name="galadriel-plan", daemon=True
                )
                self._thread.start()
            except BaseException:
                self.write_lock.release()
                raise
            return status

    def wait(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def status(self) -> dict:
        s = self._status
        if s is None:
            return {"running": False, "status": None}
        return {
            "running": self.running,
            "status": {
                "finished_at": s.finished_at,
                "total": s.total,
                "done": s.done,
                "current": s.current,
                "groups": [g.__dict__ for g in s.groups],
                "discarded": s.discarded,
                "lots_removed": s.lots_removed,
                "warnings": s.warnings,
                "error": s.error,
            },
        }

    def _run(self, prepared: list[Prepared], status: RunStatus) -> None:
        touched: set[str] = set()
        try:
            with ExifTool(self.exiftool) as et:
                for p, result in zip(prepared, status.groups, strict=True):
                    self._group(p, result, status, et, touched)
            touched |= self._archive_discarded(status)
            for lot in sorted(touched):
                self._remove_lot_if_empty(lot, status)
        except Exception as e:  # noqa: BLE001 - rapportée par status()
            log.exception("exécution du plan en échec")
            status.error = str(e)
        finally:
            self.atelier.invalidate()  # fichiers sortis de l'atelier hors d'`Atelier` (homelab#479)
            status.current = None
            status.finished_at = datetime.now().replace(microsecond=0).isoformat()
            self.write_lock.release()
            if self.after is not None:
                self.after()

    def _group(self, p: Prepared, result: GroupResult, status: RunStatus, et: ExifTool, touched: set[str]) -> None:
        folder = self.library / p.group.path
        folder.mkdir(parents=True, exist_ok=True)
        self._fix_date(p.group, status)
        rank = next_rank(folder, p.group.name)  # relu : le dossier a pu changer depuis le récapitulatif
        last = rank + len(p.items) - 1
        for item in p.items:
            e = item.entry
            status.current = f"{p.group.name} : {e.stem}"
            dest, side = folder / p.group.file_name(rank, item.ext, last=last), None
            try:
                names = archive_names(e, self.archive, status.stamp)
                if e.is_video:
                    meta, side = move_video(item, dest, et)
                else:
                    meta = write_photo(item, dest, et, reference_for(e, status.stamp, names))
            except Exception as err:  # noqa: BLE001 - une photo en échec n'arrête pas les autres
                log.warning("export de %s en échec : %s", e.key, err)
                result.failed.append({"id": e.id, "name": e.stem, "error": str(err) or type(err).__name__})
                status.done += 1
                continue
            rank += 1
            result.exported.append({"id": e.id, "name": e.stem, "file": dest.name})
            self._index(dest, meta, status, side)
            self._faces_follow(item, p.group, dest, status)
            try:
                if e.is_video and len(e.images) > 1:
                    status.warn(f"{e.key} : plusieurs vidéos du même nom, seule {e.source_file.name} est exportée")
                archive_photo(e, self.archive, status.stamp, names)
                touched.add(e.lot)
            except OSError as err:
                status.warn(f"{e.key} : exportée dans {dest.name}, original non archivé ({err})")
            if self.previews:
                self.previews.drop(e.id)
            self._remove_from_plan(e.key, status)
            status.done += 1
        self._drop_group_if_done(p.group.id, status)

    def _faces_follow(self, item: Item, group: Group, dest: Path, status: RunStatus) -> None:
        if self.people is None or item.entry.is_video:
            return
        typed = {t.name.casefold() for t in resolve(item.entry.data, group).tags}
        try:
            self.people.exported(item.entry, dest, [n for n in item.people if n.casefold() not in typed])
        except Exception as err:  # noqa: BLE001 - la photo est exportée, avec ses noms
            status.warn(f"{dest.name} : visages non suivis dans la bibliothèque ({err})")

    def _fix_date(self, group: Group, status: RunStatus) -> None:
        """Inscrit la date effective du groupe dans le plan : la photo dont elle vient va quitter l'atelier."""

        def fn(pl: Plan) -> None:
            g = pl.group(group.id)
            if g is not None and g.date is None:
                g.date = group.date

        try:
            self.atelier.update_plan(fn)
        except (InvalidFile, ValueError, OSError) as err:
            status.warn(f"{group.name} : date non inscrite dans plan.json ({err})")

    def _index(self, path: Path, meta: dict, status: RunStatus, side: Path | None = None) -> None:
        """Ajoute le fichier à l'index, comme le ferait un scan ; en échec, le prochain scan le reprendra."""
        rel = PurePosixPath(path.relative_to(self.library).as_posix())
        try:
            st = path.stat()
            entry = Entry(rel=rel, path=path, size=st.st_size, mtime_ns=st.st_mtime_ns)
            if side is not None:
                entry.sidecar, entry.sidecar_mtime_ns = side, side.stat().st_mtime_ns
            refresher = Scanner(self.db, self.library, self.thumbs_root, make_thumbs=False)
            with self.db.session() as s:
                photo = s.scalar(select(Photo).where(Photo.rel_path == rel.as_posix()))
                if photo is None:
                    photo = Photo(uid=library_photo_id(rel), rel_path=rel.as_posix())
                    with s.no_autoflush:
                        refresher.fill(s, photo, entry, meta, {}, {})
                    s.add(photo)
                else:  # ligne laissée par un fichier supprimé à la main, sans rescan
                    with s.no_autoflush:
                        refresher.fill(s, photo, entry, meta, {}, {})
                uid = photo.uid
        except Exception as err:  # noqa: BLE001
            status.warn(f"{rel} : index non mis à jour ({err}), le prochain scan l'ajoutera")
            return
        try:
            thumbs.make_thumbs(path, self.thumbs_root, uid)
        except Exception as err:  # noqa: BLE001
            status.warn(f"{rel} : miniatures non créées ({err})")

    def _remove_from_plan(self, key: str, status: RunStatus) -> None:
        """La photo quitte l'atelier : retirée de son groupe et de l'ordre de son lot."""
        try:
            self.atelier.update_plan(lambda pl: pl.forget(key))
        except (InvalidFile, ValueError, OSError) as err:
            status.warn(f"{key} : exportée mais toujours dans plan.json ({err})")

    def _drop_group_if_done(self, gid: str, status: RunStatus) -> None:
        """Retire du plan un groupe dont il ne reste aucune photo présente dans l'atelier."""
        index = self.index()

        def fn(pl: Plan) -> None:
            g = pl.group(gid)
            if g is not None and not any(k in index for k in g.photos):
                pl.groups.remove(g)

        try:
            self.atelier.update_plan(fn)
        except (InvalidFile, ValueError, OSError) as err:
            status.warn(f"groupe {gid} non retiré de plan.json ({err})")

    def _archive_discarded(self, status: RunStatus) -> set[str]:
        lots: set[str] = set()
        for lot, entries in discarded_to_archive(self.atelier).items():
            for e in entries:
                status.current = f"Écartées : {e.stem}"
                try:
                    archive_photo(e, self.archive, status.stamp)
                except OSError as err:
                    status.warn(f"{e.key} : écartée non archivée ({err})")
                    continue
                if self.previews:
                    self.previews.drop(e.id)
                status.discarded += 1
                self._remove_from_plan(e.key, status)
                lots.add(lot)
        return lots

    def _remove_lot_if_empty(self, lot: str, status: RunStatus) -> None:
        """Lot sans photo : ses autres fichiers (non pris en charge) partent à l'archive, puis le dossier est retiré."""
        d = self.atelier.root / lot
        try:
            rest = [p for p in d.iterdir() if not p.name.startswith(".")]
        except OSError:
            return
        if any(p.is_file() and is_supported(p) for p in rest) or alone(p.name for p in rest):
            return
        files = [p for p in rest if p.is_file()]
        try:
            if files:
                archive_files(files, self.archive / lot / status.stamp)
        except OSError as err:
            status.warn(f"lot {lot} : fichiers non archivés ({err})")
            return
        _remove_if_empty(d)
        if not d.exists():
            status.lots_removed.append(lot)

            def fn(pl: Plan) -> None:
                pl.lots.pop(lot, None)
                pl.presets.pop(lot, None)
                pl.arrived.pop(lot, None)
                pl.origins.pop(lot, None)

            try:
                self.atelier.update_plan(fn)
            except (InvalidFile, ValueError, OSError) as err:
                status.warn(f"lot {lot} : ordre non retiré de plan.json ({err})")
