"""Scanner de la bibliothèque : alimente l'index à partir des fichiers, sans jamais les modifier.

- Parcours récursif ; un RAW et un JPEG (ou PNG, TIFF…) du même nom dans le même dossier sont **une** photo : le JPEG
  est indexé, le RAW est noté comme fichier d'origine. Le XMP annexe (`photo.xmp` ou `photo.dng.xmp`) complète et
  remplace le XMP du fichier.
- Rescan incrémental : un fichier n'est relu que si sa taille, sa date de modification, celle de son XMP annexe ou son
  RAW associé changent. Les écritures sont validées par lots : un premier scan interrompu reprend où il en était.
- Les photos disparues ne sont retirées de l'index que si le parcours est allé au bout, et jamais quand la
  bibliothèque paraît vide alors que l'index ne l'est pas (montage absent).
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath

from sqlalchemy import delete, exists, func, select
from sqlalchemy.orm import Session, aliased

from ..db import Database
from ..db.models import AlbumTag, Folder, Photo, PhotoTag, Tag, TagCategory
from ..images import IMAGE_EXTS, RAW_EXTS
from ..service import photo_id
from . import dates, search, thumbs
from .exiftool import ExifTool

log = logging.getLogger("galadriel.scanner")

BATCH = 500
_SKIP_DIRS = {"@eaDir", "#recycle", "#snapshot", "lost+found", "$RECYCLE.BIN", "System Volume Information"}
# Ordre de préférence du fichier affiché quand plusieurs fichiers partagent un nom.
_PRIMARY = [".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff"]
_PEOPLE_ROOTS = {"personnes", "personne", "people", "person", "persons"}
_PLACE_ROOTS = {"lieux", "lieu", "places", "place", "locations"}
_JUNK_DESCRIPTIONS = {"olympus digital camera", "sony dsc", "default", "sdc", "image", "picasa"}


@dataclass
class Entry:
    rel: PurePosixPath
    path: Path
    size: int
    mtime_ns: int
    raw_rel: str | None = None
    sidecar: Path | None = None
    sidecar_mtime_ns: int | None = None


@dataclass
class ScanStats:
    started_at: str = field(default_factory=lambda: datetime.now().replace(microsecond=0).isoformat())
    finished_at: str | None = None
    seen: int = 0
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    removed: int = 0
    thumbs: int = 0
    no_date: int = 0
    errors: list[str] = field(default_factory=list)
    complete: bool = False
    current: str | None = None

    def error(self, msg: str) -> None:
        log.warning(msg)
        if len(self.errors) < 50:
            self.errors.append(msg)

    def as_dict(self) -> dict:
        return asdict(self)


# --- parcours ---------------------------------------------------------------------------------------------------------


def _skip_dir(name: str) -> bool:
    return name.startswith(".") or name in _SKIP_DIRS


def walk(root: Path, start: Path | None = None, recursive: bool = True) -> Iterator[Entry]:
    """Photos de la bibliothèque, dossier par dossier, en ordre stable. `start` : sous-dossier de `root` à parcourir
    (chemins toujours relatifs à `root`) ; `recursive=False` : ce dossier seulement."""
    for dirpath, dirnames, filenames in os.walk(start or root):
        dirnames[:] = sorted(d for d in dirnames if not _skip_dir(d)) if recursive else []
        here = Path(dirpath)
        files = {f.lower(): f for f in filenames if not f.startswith(".") and "\n" not in f}
        groups: dict[str, list[str]] = {}
        for low, name in files.items():
            ext = os.path.splitext(low)[1]
            if ext in IMAGE_EXTS:
                groups.setdefault(os.path.splitext(low)[0], []).append(name)
        for stem in sorted(groups):
            names = groups[stem]
            primary = min(names, key=_rank)
            raw = next((n for n in names if n != primary and _ext(n) in RAW_EXTS), None)
            sidecar = next(
                (
                    files[c]
                    for c in (f"{stem}.xmp", f"{primary.lower()}.xmp", f"{(raw or '').lower()}.xmp")
                    if c in files
                ),
                None,
            )
            path = here / primary
            try:
                st = path.stat()
                side_st = (here / sidecar).stat() if sidecar else None
            except OSError:
                continue
            rel = PurePosixPath(path.relative_to(root).as_posix())
            yield Entry(
                rel=rel,
                path=path,
                size=st.st_size,
                mtime_ns=st.st_mtime_ns,
                raw_rel=(rel.parent / raw).as_posix() if raw else None,
                sidecar=here / sidecar if sidecar else None,
                sidecar_mtime_ns=side_st.st_mtime_ns if side_st else None,
            )


def _ext(name: str) -> str:
    return os.path.splitext(name)[1].lower()


def _rank(name: str) -> tuple[int, str]:
    ext = _ext(name)
    return (_PRIMARY.index(ext) if ext in _PRIMARY else len(_PRIMARY), name)


# --- lecture des métadonnées ------------------------------------------------------------------------------------------


def _list(value: object) -> list[str]:
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    return [str(v).strip() for v in items if str(v).strip()]


def parse_tags(meta: dict) -> set[tuple[TagCategory, str]]:
    """Tags du fichier. Mots-clés hiérarchiques `Personnes|Paul` → personne, `Lieux|Bretagne` → lieu, sinon thème."""
    found: set[tuple[TagCategory, str]] = set()
    covered: set[str] = set()
    for h in _list(meta.get("XMP:HierarchicalSubject")):
        parts = [p.strip() for p in h.split("|") if p.strip()]
        if not parts:
            continue
        root, leaf = parts[0].lower(), parts[-1]
        category = TagCategory.THEME
        if len(parts) > 1 and root in _PEOPLE_ROOTS:
            category = TagCategory.PERSON
        elif len(parts) > 1 and root in _PLACE_ROOTS:
            category = TagCategory.PLACE
        found.add((category, leaf))
        covered.update(p.lower() for p in parts)
    for kw in _list(meta.get("XMP:Subject")) + _list(meta.get("IPTC:Keywords")):
        if kw.lower() not in covered and kw.lower() not in _PEOPLE_ROOTS | _PLACE_ROOTS:
            found.add((TagCategory.THEME, kw))
    return {(c, n[:255]) for c, n in found}


def _description(meta: dict) -> str | None:
    for key in ("XMP:Description", "EXIF:ImageDescription", "IPTC:Caption-Abstract"):
        for v in _list(meta.get(key)):
            if v.lower() not in _JUNK_DESCRIPTIONS:
                return v
    return None


def _place(meta: dict) -> str | None:
    loc = next(iter(_list(meta.get("XMP:Location"))), None)
    if loc:
        return loc[:255]
    parts = [p for k in ("XMP:City", "XMP:Country") for p in _list(meta.get(k))[:1]]
    return ", ".join(parts)[:255] or None


def _size(meta: dict) -> tuple[int | None, int | None]:
    try:
        w, h = (int(float(v)) for v in str(meta.get("Composite:ImageSize", "")).replace("x", " ").split())
    except ValueError:
        return None, None
    if meta.get("EXIF:Orientation") in (5, 6, 7, 8):  # rotation de 90° : dimensions affichées inversées
        w, h = h, w
    return w, h


def _gps(meta: dict) -> tuple[float | None, float | None]:
    try:
        lat, lon = float(meta["Composite:GPSLatitude"]), float(meta["Composite:GPSLongitude"])
    except (KeyError, TypeError, ValueError):
        return None, None
    if (lat, lon) == (0.0, 0.0) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None, None
    return lat, lon


def merge_sidecar(meta: dict, sidecar: dict) -> dict:
    """Le XMP annexe prime sur le XMP du fichier (c'est là qu'on écrit pour ne pas toucher aux RAW)."""
    if not sidecar:
        return meta
    out = {k: v for k, v in meta.items() if not k.startswith("XMP:")}
    out.update({k: v for k, v in sidecar.items() if k.startswith("XMP:")})
    return out


def photo_search_text(photo: Photo, rel: PurePosixPath) -> str:
    """Texte de recherche : dossiers du chemin, nom du fichier, description, lieu, tags."""
    return search.search_text(
        *rel.parent.parts, rel.stem, photo.description, photo.place, *(t.name for t in photo.tags)
    )


# --- scanner ----------------------------------------------------------------------------------------------------------


class Scanner:
    def __init__(
        self,
        db: Database,
        library: Path,
        thumbs_root: Path,
        *,
        batch: int = BATCH,
        workers: int | None = None,
        exiftool: str = "exiftool",
        make_thumbs: bool = True,
    ):
        self.db = db
        self.library = library
        self.thumbs_root = thumbs_root
        self.batch = batch
        self.workers = workers or min(8, os.cpu_count() or 2)
        self.exiftool = exiftool
        self.make_thumbs = make_thumbs

    def scan(self, progress: Callable[[ScanStats], None] | None = None) -> ScanStats:
        if not self.library.is_dir():
            raise FileNotFoundError(f"bibliothèque introuvable : {self.library}")
        stats = ScanStats()
        with self.db.session() as s:
            known = {
                r.rel_path: r
                for r in s.execute(
                    select(
                        Photo.rel_path, Photo.uid, Photo.size, Photo.mtime_ns, Photo.sidecar_mtime_ns, Photo.raw_path
                    )
                )
            }
        seen: set[str] = set()
        pending: list[Entry] = []
        thumb_jobs: list[tuple[Path, str]] = []

        with ExifTool(self.exiftool) as et, ThreadPoolExecutor(self.workers) as pool:
            futures = []
            for entry in walk(self.library):
                rel = entry.rel.as_posix()
                seen.add(rel)
                stats.seen += 1
                k = known.get(rel)
                if k and (k.size, k.mtime_ns, k.sidecar_mtime_ns, k.raw_path) == (
                    entry.size,
                    entry.mtime_ns,
                    entry.sidecar_mtime_ns,
                    entry.raw_rel,
                ):
                    stats.unchanged += 1
                    if self.make_thumbs and not thumbs.has_thumbs(self.thumbs_root, k.uid):
                        thumb_jobs.append((entry.path, k.uid))
                else:
                    pending.append(entry)
                if len(pending) >= self.batch:
                    thumb_jobs += self._index_batch(et, pending, known, stats)
                    pending = []
                    if progress:
                        progress(stats)
                if len(thumb_jobs) >= self.batch:
                    futures += self._submit_thumbs(pool, thumb_jobs, stats)
                    thumb_jobs = []
            if pending:
                thumb_jobs += self._index_batch(et, pending, known, stats)
            futures += self._submit_thumbs(pool, thumb_jobs, stats)
            for f in futures:
                f.result()

        if not seen and known:
            stats.error("bibliothèque vide alors que l'index ne l'est pas (montage absent ?) : suppressions ignorées")
        else:
            stats.removed = self._remove_missing(set(known) - seen)
            stats.complete = True
        with self.db.session() as s:
            stats.no_date = s.scalar(select(func.count()).select_from(Photo).where(Photo.year.is_(None))) or 0
        stats.current = None
        stats.finished_at = datetime.now().replace(microsecond=0).isoformat()
        if progress:
            progress(stats)
        return stats

    def index_files(self, rels: list[str]) -> ScanStats:
        """(Ré)indexe des photos précises, par exemple remises en place depuis la corbeille (library.ops).

        Les miniatures manquantes sont refaites tout de suite jusqu'à 200 photos ; au-delà, par le prochain scan.
        """
        stats = ScanStats()
        wanted = set(rels)
        entries: list[Entry] = []
        for folder in sorted({str(PurePosixPath(r).parent) for r in wanted}):
            start = self.library if folder in ("", ".") else self.library / folder
            entries += [e for e in walk(self.library, start, recursive=False) if e.rel.as_posix() in wanted]
        with self.db.session() as s:
            known = set(
                s.scalars(select(Photo.rel_path).where(Photo.rel_path.in_([e.rel.as_posix() for e in entries])))
            )
        jobs: list[tuple[Path, str]] = []
        with ExifTool(self.exiftool) as et:
            for i in range(0, len(entries), self.batch):
                jobs += self._index_batch(et, entries[i : i + self.batch], dict.fromkeys(known), stats)
        missing = [(src, uid) for src, uid in jobs if not thumbs.has_thumbs(self.thumbs_root, uid)]
        if len(missing) <= 200:
            for src, uid in missing:
                try:
                    thumbs.make_thumbs(src, self.thumbs_root, uid)
                    stats.thumbs += 1
                except Exception as e:  # noqa: BLE001 - miniature refaite au prochain scan
                    stats.error(f"miniature impossible : {src} ({e})")
        stats.complete = True
        stats.finished_at = datetime.now().replace(microsecond=0).isoformat()
        return stats

    # --- lots ---

    def _index_batch(self, et: ExifTool, entries: list[Entry], known: dict, stats: ScanStats) -> list[tuple[Path, str]]:
        stats.current = entries[-1].rel.parent.as_posix()
        metas = et.read([e.path for e in entries])
        side_paths = [e.sidecar for e in entries if e.sidecar]
        sides = dict(zip(side_paths, et.read(side_paths), strict=True))
        jobs: list[tuple[Path, str]] = []
        with self.db.session() as s:
            folders: dict[str, int] = {}
            tags: dict[tuple[TagCategory, str], Tag] = {}
            for entry, meta in zip(entries, metas, strict=True):
                if not meta:
                    stats.error(f"métadonnées illisibles : {entry.rel}")
                meta = merge_sidecar(meta, sides.get(entry.sidecar, {}) if entry.sidecar else {})
                rel = entry.rel.as_posix()
                photo = s.scalar(select(Photo).where(Photo.rel_path == rel)) if rel in known else None
                is_new = photo is None
                if is_new:
                    photo = Photo(uid=photo_id(entry.rel), rel_path=rel)
                with s.no_autoflush:  # la photo n'est écrite qu'une fois complète (dossier, date…)
                    self.fill(s, photo, entry, meta, folders, tags)
                if is_new:
                    s.add(photo)
                    stats.added += 1
                else:
                    stats.updated += 1
                jobs.append((entry.path, photo.uid))
        return jobs if self.make_thumbs else []

    def fill(self, s: Session, photo: Photo, entry: Entry, meta: dict, folders: dict, tags: dict) -> None:
        """Renseigne une photo de l'index d'après son fichier (aussi utilisé après une écriture, library.writer)."""
        photo.folder_id = self._folder(s, entry.rel.parent.as_posix() if entry.rel.parent.parts else "", folders)
        photo.size, photo.mtime_ns = entry.size, entry.mtime_ns
        photo.sidecar_mtime_ns, photo.raw_path = entry.sidecar_mtime_ns, entry.raw_rel
        photo.width, photo.height = _size(meta)
        resolved, exif_trusted = dates.resolve(meta, entry.rel)
        photo.set_date(resolved.when, resolved.precision, resolved.source)
        photo.description = _description(meta)
        photo.place = _place(meta)
        # GPS d'un scan au téléphone = lieu du scan, pas de la photo : ignoré quand l'EXIF n'est pas celui de la prise.
        photo.lat, photo.lon = _gps(meta) if exif_trusted else (None, None)
        photo.indexed_at = datetime.now().replace(microsecond=0)
        photo.tags = [self._tag(s, c, n, tags) for c, n in sorted(parse_tags(meta))]
        photo.search_text = photo_search_text(photo, entry.rel)

    def _folder(self, s: Session, rel: str, cache: dict[str, int]) -> int:
        if rel in cache:
            return cache[rel]
        fid = s.scalar(select(Folder.id).where(Folder.rel_path == rel))
        if fid is None:
            parent = None if rel == "" else self._folder(s, rel.rsplit("/", 1)[0] if "/" in rel else "", cache)
            folder = Folder(rel_path=rel, name=rel.rsplit("/", 1)[-1], parent_id=parent)
            s.add(folder)
            s.flush()
            fid = folder.id
        cache[rel] = fid
        return fid

    def _tag(self, s: Session, category: TagCategory, name: str, cache: dict) -> Tag:
        key = (category, name)
        if key not in cache:
            tag = s.scalar(select(Tag).where(Tag.category == category, Tag.name == name))
            if tag is None:
                tag = Tag(category=category, name=name)
                s.add(tag)
            cache[key] = tag
        return cache[key]

    def _submit_thumbs(self, pool: ThreadPoolExecutor, jobs: list[tuple[Path, str]], stats: ScanStats) -> list:
        lock = threading.Lock()

        def run(src: Path, uid: str) -> None:
            try:
                thumbs.make_thumbs(src, self.thumbs_root, uid)
                with lock:
                    stats.thumbs += 1
            except Exception as e:  # noqa: BLE001 - une image illisible ne bloque pas le scan
                stats.error(f"miniature impossible : {src.relative_to(self.library)} ({e})")

        return [pool.submit(run, src, uid) for src, uid in jobs]

    # --- suppressions ---

    def _remove_missing(self, gone: set[str]) -> int:
        removed = 0
        paths = sorted(gone)
        with self.db.session() as s:
            for i in range(0, len(paths), self.batch):
                chunk = paths[i : i + self.batch]
                for uid in s.scalars(select(Photo.uid).where(Photo.rel_path.in_(chunk))):
                    thumbs.remove_thumbs(self.thumbs_root, uid)
                removed += s.execute(delete(Photo).where(Photo.rel_path.in_(chunk))).rowcount or 0
            # Dossiers devenus vides (sans photo ni sous-dossier), en remontant l'arborescence ; un dossier vide qui
            # existe encore sur disque (créé depuis l'interface, library.ops) reste dans l'index.
            while True:
                child = aliased(Folder)
                empty = select(Folder.id, Folder.rel_path).where(
                    Folder.rel_path != "",
                    ~exists().where(Photo.folder_id == Folder.id),
                    ~exists().where(child.parent_id == Folder.id),
                )
                ids = [fid for fid, rel in s.execute(empty) if not (self.library / rel).is_dir()]
                if not ids:
                    break
                s.execute(delete(Folder).where(Folder.id.in_(ids)))
            # Tags qui ne servent plus à aucune photo ni à aucun album.
            s.execute(
                delete(Tag).where(
                    ~exists().where(PhotoTag.tag_id == Tag.id),
                    ~exists().where(AlbumTag.tag_id == Tag.id),
                )
            )
        return removed
