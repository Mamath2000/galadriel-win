"""Écriture dans les fichiers de la bibliothèque (tags, date, lieu, description), puis dans l'index.

Les fichiers sont la référence (le scan les relit) : une modification n'existe que si elle est écrite dans le fichier.

- JPEG, PNG, TIFF, WebP : XMP (et EXIF / IPTC) écrits **dans le fichier** ;
- photo qui a déjà un XMP annexe : écrit **dans l'annexe** ;
- RAW seul, vidéo : XMP **annexe** créé au besoin (`photo.xmp`), le RAW ou la vidéo n'est jamais touché.

Champs : tags `XMP-dc:Subject`, `XMP-lr:HierarchicalSubject` (`Personnes|Paul`, `Lieux|Bretagne`, le nom seul pour un
thème), `IPTC:Keywords` ; date `XMP-photoshop:DateCreated` à sa précision (`1985`, `1985:07`…) et, dans les fichiers,
`EXIF:DateTimeOriginal` / `CreateDate` ; lieu `XMP-iptcCore:Location` ; description `XMP-dc:Description` et, dans les
fichiers, `EXIF:ImageDescription` / `IPTC:Caption-Abstract`. exiftool écrit dans un fichier temporaire, puis
le substitue. Après écriture, chaque fichier est relu et la photo recalculée comme au scan (`Scanner.fill`).
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Protocol

from sqlalchemy import exists, select

from ..db import Database
from ..db.models import AlbumTag, DateSource, Photo, PhotoTag, Tag, TagCategory
from ..images import RAW_EXTS
from ..metadata import _DATE_RE, exif_datetime, xmp_date
from ..video import is_video
from . import dates
from .exiftool import ExifTool
from .scanner import Entry, Scanner, merge_sidecar, parse_tags

BATCH = 200
MAX_PHOTOS = 5000
ROOTS = {TagCategory.PERSON: "Personnes", TagCategory.PLACE: "Lieux"}
# Une écriture à la fois par bibliothèque (et pas pendant un scan) : voir library.job et l'API. Chaque instance a sa
# bibliothèque, donc son verrou : l'écriture de l'une ne bloque pas les autres (homelab#456).
_LOCKS: dict[Path, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def write_lock(library: Path) -> threading.Lock:
    """Verrou d'écriture de la bibliothèque `library`, partagé par le scan, les écritures de métadonnées, les opérations
    sur les fichiers et l'exécution du plan de l'atelier. Le même chemin donne toujours le même verrou."""
    key = Path(library).resolve()
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


UNSET = object()  # champ non modifié (None ou "" = effacé)


class WriteError(ValueError):
    pass


def check_name(name: str) -> str:
    name = " ".join(name.split())
    if not name or len(name) > 100 or "|" in name or "," in name:
        raise WriteError(f"nom de tag invalide : {name!r} (1 à 100 caractères, sans « | » ni « , »)")
    return name


def check_text(value: str | None, what: str, limit: int) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if "\n" in value or "\r" in value:
        value = " ".join(value.split())
    if len(value) > limit:
        raise WriteError(f"{what} trop long ({limit} caractères au plus)")
    return value or None


def check_date(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    value = value.strip()
    m = _DATE_RE.match(value)
    if m:
        y, mo, d, hh, mm, ss = (int(v) if v else None for v in m.groups())
        try:
            datetime(y, mo or 1, d or 1, hh or 0, mm or 0, ss or 0)  # mois 13, 31 février…
            return value
        except ValueError:
            pass
    raise WriteError("date invalide : AAAA, AAAA-MM, AAAA-MM-JJ ou AAAA-MM-JJ HH:MM")


def check_orientation(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 8:
        raise WriteError("orientation invalide (1 à 8)")
    return value


def check_gps(value: object) -> object:
    """Coordonnées (latitude, longitude) en degrés décimaux ; `UNSET` et `None` passent tels quels."""
    if value is UNSET or value is None:
        return value
    try:
        lat, lon = (float(v) for v in value)  # type: ignore[union-attr]
    except (TypeError, ValueError):
        raise WriteError("coordonnées GPS invalides") from None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise WriteError("coordonnées GPS hors limites")
    return (lat, lon)


def hierarchical(category: TagCategory, name: str) -> str:
    root = ROOTS.get(category)
    return f"{root}|{name}" if root else name


@dataclass
class Change:
    """Ce qu'on écrit : tags ajoutés / retirés et champs remplacés (`UNSET` = inchangé, `None` = effacé)."""

    add: list[tuple[TagCategory, str]] = field(default_factory=list)
    remove: list[tuple[TagCategory, str]] = field(default_factory=list)
    date: str | None | object = UNSET
    place: str | None | object = UNSET
    description: str | None | object = UNSET
    gps: tuple[float, float] | None | object = UNSET  # (latitude, longitude) ; dans l'annexe pour une vidéo
    orientation: int | object = UNSET  # orientation EXIF 1 à 8 (rotation, miroir) ; sans toucher aux pixels

    def normalized(self) -> Change:
        add = sorted({(c, check_name(n)) for c, n in self.add})
        remove = sorted({(c, check_name(n)) for c, n in self.remove} - set(add))
        return Change(
            add=add,
            remove=remove,
            date=self.date if self.date is UNSET else check_date(self.date),  # type: ignore[arg-type]
            place=self.place if self.place is UNSET else check_text(self.place, "lieu", 255),  # type: ignore[arg-type]
            description=(
                self.description if self.description is UNSET else check_text(self.description, "description", 2000)  # type: ignore[arg-type]
            ),
            gps=check_gps(self.gps),
            orientation=self.orientation if self.orientation is UNSET else check_orientation(self.orientation),
        )

    def empty(self) -> bool:
        return (
            not self.add
            and not self.remove
            and all(v is UNSET for v in (self.date, self.place, self.description, self.gps, self.orientation))
        )

    def args(self, in_file: bool) -> list[str]:
        """Options exiftool. `in_file` : écriture dans l'image (EXIF / IPTC possibles), sinon XMP annexe."""
        a: list[str] = []
        for op, tags in (("-=", self.remove), ("+=", self.add)):
            for category, name in tags:
                fields = [("XMP-dc:Subject", name), ("XMP-lr:HierarchicalSubject", hierarchical(category, name))]
                if in_file:
                    fields.append(("IPTC:Keywords", name))
                for tag, value in fields:
                    if op == "+=":
                        a.append(f"-{tag}-={value}")  # -= avant += : pas de doublon
                    a.append(f"-{tag}{op}{value}")
        if self.date is not UNSET:
            d = self.date
            a.append(f"-XMP-photoshop:DateCreated={xmp_date(d) if d else ''}")
            if in_file:
                full = exif_datetime(d) if d else ""
                a += [f"-EXIF:DateTimeOriginal={full}", f"-EXIF:CreateDate={full}"]
        if self.place is not UNSET:
            a.append(f"-XMP-iptcCore:Location={self.place or ''}")
            if self.place is None:  # effacer le lieu affiché, quelle que soit sa source
                a += ["-XMP-photoshop:City=", "-XMP-photoshop:Country="]
        if self.description is not UNSET:
            a.append(f"-XMP-dc:Description={self.description or ''}")
            if in_file:
                a += [
                    f"-EXIF:ImageDescription={self.description or ''}",
                    f"-IPTC:Caption-Abstract={self.description or ''}",
                ]
        if self.gps is not UNSET:
            if not in_file:
                lat, lon = self.gps or ("", "")  # type: ignore[misc]
                a += [f"-XMP-exif:GPSLatitude={lat}", f"-XMP-exif:GPSLongitude={lon}"]
            elif self.gps:
                lat, lon = self.gps  # type: ignore[misc]
                a += [
                    f"-GPSLatitude={abs(lat)}",
                    f"-GPSLatitudeRef={'N' if lat >= 0 else 'S'}",
                    f"-GPSLongitude={abs(lon)}",
                    f"-GPSLongitudeRef={'E' if lon >= 0 else 'W'}",
                ]
            else:
                a.append("-GPS:all=")
        if self.orientation is not UNSET:
            if not in_file:
                raise WriteError("rotation et miroir : photo écrite dans un XMP annexe, orientation impossible")
            a.append(f"-EXIF:Orientation#={self.orientation}")
        if in_file and (self.add or self.remove or self.description is not UNSET):
            a.append("-codedcharacterset=utf8")
        return a

    def verify(self, meta: dict) -> str | None:
        """Erreur si le fichier relu ne contient pas ce qui a été écrit."""
        tags = parse_tags(meta)
        if not set(self.add) <= tags or tags & set(self.remove):
            return "tags non écrits"
        if self.date is not UNSET:
            got = dates.parse_xmp(meta.get("XMP:DateCreated"))
            want = dates.parse_xmp(xmp_date(self.date)) if self.date else None  # type: ignore[arg-type]
            if got != want:
                return "date non écrite"
        if self.place is not UNSET and (meta.get("XMP:Location") or None) != self.place:
            return "lieu non écrit"
        if self.description is not UNSET and (str(meta.get("XMP:Description") or "") or None) != self.description:
            return "description non écrite"
        if self.gps is not UNSET:
            lat, lon = meta.get("Composite:GPSLatitude"), meta.get("Composite:GPSLongitude")
            if self.gps is None:
                if lat is not None:
                    return "coordonnées GPS non effacées"
            else:
                try:
                    ok = abs(float(lat) - self.gps[0]) < 1e-5 and abs(float(lon) - self.gps[1]) < 1e-5  # type: ignore[index, arg-type]
                except (TypeError, ValueError):
                    ok = False
                if not ok:
                    return "coordonnées GPS non écrites"
        if self.orientation is not UNSET and meta.get("EXIF:Orientation") != self.orientation:
            return "orientation non écrite"
        return None


def find_sidecar(src: Path, raw_name: str | None) -> Path | None:
    """XMP annexe existant d'une photo, avec les mêmes noms que le scanner (`x.xmp`, `x.jpg.xmp`, `x.dng.xmp`)."""
    try:
        names = {n.lower(): n for n in os.listdir(src.parent)}
    except OSError:
        return None
    for cand in (f"{src.stem.lower()}.xmp", f"{src.name.lower()}.xmp", f"{(raw_name or '').lower()}.xmp"):
        if cand in names:
            return src.parent / names[cand]
    return None


@dataclass
class Target:
    photo_id: int
    uid: str
    src: Path
    sidecar: Path | None  # où écrire si annexe (existant ou à créer)
    create_sidecar: bool = False


@dataclass
class WriteResult:
    photos: int = 0
    updated: int = 0
    failed: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"photos": self.photos, "updated": self.updated, "failed": self.failed}


def plan(library: Path, photos: list[Photo]) -> list[Target]:
    out = []
    for p in photos:
        src = library / p.rel_path
        raw_name = p.raw_path.rsplit("/", 1)[-1] if p.raw_path else None
        side = find_sidecar(src, raw_name)
        if side is not None:
            out.append(Target(p.id, p.uid, src, side))
        elif src.suffix.lower() in RAW_EXTS or is_video(src):
            out.append(Target(p.id, p.uid, src, src.with_suffix(".xmp"), create_sidecar=True))
        else:
            out.append(Target(p.id, p.uid, src, None))
    return out


def write(
    db: Database,
    library: Path,
    photo_ids: list[int],
    change: Change,
    exiftool: str = "exiftool",
    journal: Journal | None = None,
    thumbs_root: Path | None = None,
) -> WriteResult:
    """Écrit `change` dans les fichiers des photos, les relit, puis met l'index à jour. `journal` : relève les valeurs
    d'avant (champs touchés seulement) pour pouvoir annuler, puis inscrit l'opération (library.ops, homelab#423)."""
    change = change.normalized()
    if change.empty():
        raise WriteError("rien à modifier")
    if len(photo_ids) > MAX_PHOTOS:
        raise WriteError(f"au plus {MAX_PHOTOS} photos à la fois")
    result = WriteResult(photos=len(photo_ids))
    if not photo_ids:
        return result
    lock = write_lock(library)
    if not lock.acquire(blocking=False):
        raise BlockingIOError("une écriture est déjà en cours")
    try:
        with db.session() as s:
            targets = plan(library, list(s.scalars(select(Photo).where(Photo.id.in_(photo_ids)))))
        beside = [t for t in targets if t.sidecar is not None]
        if change.orientation is not UNSET and any(is_video(t.src) for t in beside):
            raise WriteError("une vidéo ne se tourne pas : son fichier n'est jamais modifié")
        # une vidéo garde sa position dans l'annexe : rien n'y est écrit d'autre
        if (change.orientation is not UNSET and beside) or (
            change.gps is not UNSET and any(not is_video(t.src) for t in beside)
        ):
            raise WriteError(
                "rotation, miroir et GPS : écrits dans l'image, pas dans un XMP annexe (photo avec annexe)"
            )
        with ExifTool(exiftool) as et:
            before = journal.snapshot(et, library, targets, change) if journal else None
            for i in range(0, len(targets), BATCH):
                _batch(db, library, et, targets[i : i + BATCH], change, result)
            if journal and before is not None:
                journal.record(et, library, targets, before, change, result)
        with db.session() as s:
            _drop_orphans(s, [n for _, n in change.remove])
        if thumbs_root is not None and change.orientation is not UNSET:
            remake_thumbs(db, library, thumbs_root, photo_ids)
    finally:
        lock.release()
    return result


def apply_tags(
    db: Database,
    library: Path,
    photo_ids: list[int],
    add: list[tuple[TagCategory, str]],
    remove: list[tuple[TagCategory, str]],
    exiftool: str = "exiftool",
    journal: Journal | None = None,
) -> WriteResult:
    return write(db, library, photo_ids, Change(add=add, remove=remove), exiftool, journal)


class Journal(Protocol):
    """Journal des modifications (library.ops.EditJournal)."""

    def snapshot(self, et: ExifTool, library: Path, targets: list[Target], change: Change) -> dict: ...

    def record(
        self, et: ExifTool, library: Path, targets: list[Target], before: dict, change: Change, result: WriteResult
    ) -> None: ...


# Noms au plus court : le `-` de `-=` (tag retiré) n'en fait pas partie, sinon la valeur d'avant n'est pas relevée.
_TAG_ARG = re.compile(r"^-([A-Za-z][A-Za-z0-9-]*?(?::[A-Za-z][A-Za-z0-9-]*?)?)[-+]?#?=")


def touched_tags(change: Change, in_file: bool) -> list[str]:
    """Champs exiftool que `change` écrit (pour relever leur valeur avant écriture, et les rétablir)."""
    names = []
    for arg in change.args(in_file):
        m = _TAG_ARG.match(arg)
        if m and m.group(1).lower() != "codedcharacterset":
            names.append(m.group(1))
    return list(dict.fromkeys(names))


def remake_thumbs(db: Database, library: Path, thumbs_root: Path, photo_ids: list[int]) -> None:
    """Refait les miniatures (l'orientation a changé) ; une photo illisible garde ses anciennes."""
    from . import thumbs

    with db.session() as s:
        jobs = [(library / p.rel_path, p.uid) for p in s.scalars(select(Photo).where(Photo.id.in_(photo_ids)))]
    for src, uid in jobs:
        try:
            thumbs.make_thumbs(src, thumbs_root, uid)
        except OSError:
            pass


def refresh(db: Database, library: Path, photo_ids: list[int], et: ExifTool) -> None:
    """Relit les fichiers des photos et recalcule leur entrée dans l'index, comme le scan."""
    with db.session() as s:
        targets = plan(library, list(s.scalars(select(Photo).where(Photo.id.in_(photo_ids)))))
    targets = [t for t in targets if t.src.is_file()]
    metas = et.read([t.src for t in targets])
    side_paths = [t.sidecar for t in targets if t.sidecar is not None and t.sidecar.is_file()]
    sides = dict(zip(side_paths, et.read(side_paths), strict=True))
    refresher = Scanner(db, library, library, make_thumbs=False)
    with db.session() as s:
        folders: dict = {}
        tags: dict = {}
        for t, meta in zip(targets, metas, strict=True):
            side = t.sidecar if t.sidecar in sides else None
            p = s.get(Photo, t.photo_id)
            st = t.src.stat()
            side_st = side.stat() if side else None
            entry = Entry(
                rel=PurePosixPath(p.rel_path),
                path=t.src,
                size=st.st_size,
                mtime_ns=st.st_mtime_ns,
                raw_rel=p.raw_path,
                sidecar=side,
                sidecar_mtime_ns=side_st.st_mtime_ns if side_st else None,
            )
            with s.no_autoflush:
                refresher.fill(s, p, entry, merge_sidecar(meta, sides.get(side, {}) if side else {}), folders, tags)


def _batch(db: Database, library: Path, et: ExifTool, targets: list[Target], change: Change, result: WriteResult):
    embedded = [t for t in targets if t.sidecar is None and t.src.is_file()]
    existing_side = [t for t in targets if t.sidecar is not None and not t.create_sidecar]
    new_side = [t for t in targets if t.create_sidecar and t.src.is_file()]
    written = embedded + existing_side + new_side
    for t in targets:
        if t not in written:
            result.failed.append({"uid": t.uid, "error": "fichier absent de la bibliothèque"})

    if embedded:
        et.run(["-overwrite_original", *change.args(in_file=True), *(str(t.src) for t in embedded)])
    if existing_side:
        et.run(["-overwrite_original", *change.args(in_file=False), *(str(t.sidecar) for t in existing_side)])
    if new_side:
        # XMP annexe créé à partir du XMP du RAW (s'il en a), plus les changements : `-o %d%f.xmp` = même dossier.
        creation = replace(change, remove=[], orientation=UNSET)
        et.run(["-o", "%d%f.xmp", *creation.args(in_file=False), *(str(t.src) for t in new_side)])

    metas = et.read([t.src for t in written])
    side_paths = [t.sidecar for t in written if t.sidecar is not None]
    sides = dict(zip(side_paths, et.read(side_paths), strict=True))
    refresher = Scanner(db, library, library, make_thumbs=False)
    with db.session() as s:
        folders: dict = {}
        tags: dict = {}
        for t, meta in zip(written, metas, strict=True):
            side_meta = sides.get(t.sidecar, {}) if t.sidecar else {}
            merged = merge_sidecar(meta, side_meta)
            if err := change.verify(merged):
                result.failed.append({"uid": t.uid, "error": f"{err} (fichier en lecture seule ?)"})
                continue
            p = s.get(Photo, t.photo_id)
            st = t.src.stat()
            side_st = t.sidecar.stat() if t.sidecar is not None and t.sidecar.is_file() else None
            entry = Entry(
                rel=PurePosixPath(p.rel_path),
                path=t.src,
                size=st.st_size,
                mtime_ns=st.st_mtime_ns,
                raw_rel=p.raw_path,
                sidecar=t.sidecar if side_st else None,
                sidecar_mtime_ns=side_st.st_mtime_ns if side_st else None,
            )
            with s.no_autoflush:
                refresher.fill(s, p, entry, merged, folders, tags)
            if change.date is not UNSET and change.date:
                p.date_source = DateSource.MANUAL
            result.updated += 1


def _drop_orphans(s, names: list[str]) -> None:
    if not names:
        return
    for tag in s.scalars(select(Tag).where(Tag.name.in_(names))):
        used = s.scalar(select(exists().where(PhotoTag.tag_id == tag.id))) or s.scalar(
            select(exists().where(AlbumTag.tag_id == tag.id))
        )
        if not used:
            s.delete(tag)
