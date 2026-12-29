"""Scanner de la bibliothèque : alimente l'index à partir des fichiers, sans jamais les modifier.

- Vidéos (`app/video.py`) : indexées comme des photos, sauf celle qui a le nom d'une photo (photo animée).
- Parcours récursif ; un RAW et un JPEG (ou PNG, TIFF…) du même nom dans le même dossier sont **une** photo : le JPEG
  est indexé, le RAW est noté comme fichier d'origine. Le XMP annexe (`photo.xmp` ou `photo.dng.xmp`) complète et
  remplace le XMP du fichier.
- Rescan incrémental : un fichier n'est relu que si sa taille, sa date de modification, celle de son XMP annexe ou son
  RAW associé changent. Les écritures sont validées par lots : un premier scan interrompu reprend où il en était.
- Les photos disparues ne sont retirées de l'index que si le parcours est allé au bout, et jamais quand la
  bibliothèque paraît vide alors que l'index ne l'est pas (montage absent). Un dossier ou un fichier présent mais
  illisible (droits, coupure réseau, verrou) n'est pas une disparition : ses photos restent, l'erreur est signalée.
- Dans GalWin, une photo disparue va dans la **corbeille** (`library/trash.py`) : sa fiche et sa miniature, puisque le
  fichier n'existe plus. Retrouvée ailleurs (même taille, même date), elle n'a été que renommée ou déplacée.
- `Scanner.report` nomme tout ce que le scan a trouvé, pour l'écran qui le montre avec les miniatures (`ScanJob`).
- `.galadriel.json` de chaque dossier (`folder_meta`, homelab#509) : un dossier dont l'identité est connue à un autre
  chemin a été renommé ou déplacé (par GalWin) ; il est **renommé sur place** dans l'index, avec ses sous-dossiers et
  ses photos, qui gardent leurs lignes (partages, favoris, tags). Puis les favoris de chaque dossier qui a ce fichier
  suivent ce qu'il dit. Fichier illisible, identité en double, favori sans photo : ignorés et journalisés.
"""

from __future__ import annotations

import logging
import os
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath

from sqlalchemy import delete, exists, func, select
from sqlalchemy.orm import Session, aliased, selectinload

from .. import fsutil
from ..db import Database
from ..db.models import AlbumTag, Favorite, Folder, Photo, PhotoTag, Tag, TagCategory
from ..images import IMAGE_EXTS, RAW_EXTS
from ..service import photo_id
from ..video import alone
from . import dates, folder_meta, search, thumbs
from .exiftool import ExifTool
from .trash import Trash

log = logging.getLogger("galadriel.scanner")

BATCH = 500
_SKIP_DIRS = {"@eaDir", "#recycle", "#snapshot", "lost+found", "$RECYCLE.BIN", "System Volume Information"}
# Ordre de préférence du fichier affiché quand plusieurs fichiers partagent un nom.
_PRIMARY = [".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".mp4", ".mov"]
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
    renamed: int = 0  # photos renommées ou déplacées hors de GalWin : ni ajoutées ni retirées
    moved: int = 0  # dossiers renommés ou déplacés, suivis par leur identité (`.galadriel.json`)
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


@dataclass
class ScanReport:
    """Ce qu'un scan a trouvé, photo par photo (`{uid, rel}`, et `from` pour une photo renommée)."""

    added: list[dict] = field(default_factory=list)
    updated: list[dict] = field(default_factory=list)
    renamed: list[dict] = field(default_factory=list)
    missing: list[dict] = field(default_factory=list)
    folders: list[dict] = field(default_factory=list)  # dossiers renommés ou déplacés (`from`, `to`)
    trash: int | None = None  # entrée de la corbeille où sont les disparues

    def __bool__(self) -> bool:
        return bool(self.added or self.updated or self.renamed or self.missing or self.folders)


# --- parcours ---------------------------------------------------------------------------------------------------------


def _skip_dir(name: str) -> bool:
    return name.startswith(".") or name in _SKIP_DIRS


def walk(
    root: Path,
    start: Path | None = None,
    recursive: bool = True,
    unreadable: Callable[[str, OSError], None] | None = None,
) -> Iterator[Entry]:
    """Photos de la bibliothèque, dossier par dossier, en ordre stable. `start` : sous-dossier de `root` à parcourir
    (chemins toujours relatifs à `root`) ; `recursive=False` : ce dossier seulement. `unreadable` reçoit le chemin
    relatif de chaque dossier ou photo qui n'a pas pu être lu (`.` : la racine), sautés sinon en silence."""

    def report(path: str | Path, e: OSError) -> None:
        if unreadable is not None:
            unreadable(Path(path).relative_to(root).as_posix(), e)

    for dirpath, dirnames, filenames in os.walk(start or root, onerror=lambda e: report(e.filename or root, e)):
        dirnames[:] = sorted(d for d in dirnames if not _skip_dir(d)) if recursive else []
        here = Path(dirpath)
        files = {f.lower(): f for f in filenames if not f.startswith(".") and "\n" not in f}
        groups: dict[str, list[str]] = {}
        for low, name in files.items():
            ext = os.path.splitext(low)[1]
            if ext in IMAGE_EXTS:
                groups.setdefault(os.path.splitext(low)[0], []).append(name)
        for name in alone(files.values()):  # la vidéo d'une photo animée suit sa photo, sans entrée à elle
            groups.setdefault(os.path.splitext(name.lower())[0], []).append(name)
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
            except OSError as e:
                report(path, e)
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


def _within(rel: str, tops: list[str]) -> bool:
    """`rel` est l'un de ces chemins, ou dessous (`.` : tout)."""
    return any(top in (".", rel) or rel.startswith(top + "/") for top in tops)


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
    # rotation de 90° : dimensions affichées inversées
    if meta.get("EXIF:Orientation") in (5, 6, 7, 8) or meta.get("Composite:Rotation") in (90, 270):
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
    if "XMP:GPSLatitude" in sidecar and "XMP:GPSLongitude" in sidecar:
        out["Composite:GPSLatitude"] = sidecar["XMP:GPSLatitude"]
        out["Composite:GPSLongitude"] = sidecar["XMP:GPSLongitude"]
    return out


def photo_search_text(photo: Photo, rel: PurePosixPath, tags: list[str] | None = None) -> str:
    """Texte de recherche : dossiers du chemin, nom du fichier, description, lieu, tags (`tags` : ceux-là seulement)."""
    names = [t.name for t in photo.tags] if tags is None else tags
    return search.search_text(*rel.parent.parts, rel.stem, photo.description, photo.place, *names)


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
        trash: Trash | None = None,
    ):
        self.db = db
        self.library = library
        self.thumbs_root = thumbs_root
        self.batch = batch
        self.workers = workers or min(8, os.cpu_count() or 2)
        self.exiftool = exiftool
        self.make_thumbs = make_thumbs
        self.trash = trash  # où vont les photos disparues ; sans elle, elles sortent seulement de l'index
        self.report = ScanReport()
        self._parked: dict[str, str] = {}  # chemin provisoire -> chemin d'origine (`_follow_moves`)
        self._new: dict[tuple, list[dict]] = {}  # photos ajoutées, par taille, date et extension

    def scan(self, progress: Callable[[ScanStats], None] | None = None) -> ScanStats:
        if not self.library.is_dir():
            raise FileNotFoundError(f"bibliothèque introuvable : {self.library}")
        stats = ScanStats()
        self.report, self._new, self._parked = ScanReport(), {}, {}
        metas = self._metas(stats)
        self._follow_moves(metas, stats)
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
        blocked: list[str] = []  # présents mais illisibles : on ne conclut rien sur ce qu'ils contiennent

        def unreadable(rel: str, e: OSError) -> None:
            blocked.append(rel)
            stats.error(f"illisible : {rel} ({e.strerror or e}) ; ses photos restent dans l'index")

        pending: list[Entry] = []
        thumb_jobs: list[tuple[Path, str]] = []

        with ExifTool(self.exiftool) as et, ThreadPoolExecutor(self.workers) as pool:
            futures = []
            for entry in walk(self.library, unreadable=unreadable):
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
            self._remove_missing({r for r in set(known) - seen if not _within(r, blocked)}, stats)
            stats.complete = True
        self._apply_metas(metas, stats)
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
                    self.report.added.append(item := {"uid": photo.uid, "rel": rel})
                    self._new.setdefault((entry.size, entry.mtime_ns, _ext(rel)), []).append(item)
                else:
                    stats.updated += 1
                    self.report.updated.append({"uid": photo.uid, "rel": rel})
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

    # --- identité des dossiers et favoris (`.galadriel.json`, homelab#509) ---

    def _metas(self, stats: ScanStats) -> dict[str, folder_meta.Meta]:
        """Le `.galadriel.json` lisible de chaque dossier parcouru, par chemin relatif ("" : la racine)."""
        out: dict[str, folder_meta.Meta] = {}
        for dirpath, dirnames, filenames in os.walk(self.library):
            dirnames[:] = sorted(d for d in dirnames if not _skip_dir(d))
            if folder_meta.META not in filenames:
                continue
            meta = folder_meta.read(Path(dirpath))
            rel = Path(dirpath).relative_to(self.library).as_posix()
            if meta is None:
                stats.error(f"{rel if rel != '.' else ''}/{folder_meta.META} illisible : ignoré")
                continue
            out["" if rel == "." else rel] = meta
        return out

    @staticmethod
    def _unique(metas: dict[str, folder_meta.Meta], stats: ScanStats) -> dict[str, str]:
        """Identité -> chemin, sans les identités présentes deux fois (copie d'un dossier) : ignorées."""
        count = Counter(m.id for m in metas.values())
        for fid, n in count.items():
            if n > 1:
                where = ", ".join(sorted(rel or "/" for rel, m in metas.items() if m.id == fid))
                stats.error(f"même identité de dossier dans {where} : ignorée")
        return {m.id: rel for rel, m in metas.items() if count[m.id] == 1}

    def _follow_moves(self, metas: dict[str, folder_meta.Meta], stats: ScanStats) -> None:
        """Avant le parcours : chaque dossier de l'index dont l'identité est maintenant ailleurs y est renommé sur
        place, le moins profond d'abord (ses sous-dossiers suivent). Le dossier de l'index qui occupe déjà la place est
        mis de côté (chemin provisoire) : s'il a bougé lui aussi il suit au tour suivant, sinon ses photos sont
        retirées."""
        where = self._unique(metas, stats)
        if not where:
            return
        renames: list[tuple[str, str]] = []
        with self.db.session() as s:
            for _ in range(2 * len(where) + 10):
                rows = s.scalars(select(Folder).where(Folder.uid.is_not(None))).all()
                moves = [(f, where[f.uid]) for f in rows if f.uid in where and f.rel_path != where[f.uid]]
                if not moves:
                    break
                f, new = min(moves, key=lambda m: (m[0].rel_path.count("/"), m[0].rel_path))
                old = f.rel_path
                if not new or not old:  # la racine ne se déplace pas : identité copiée, ignorée
                    stats.error(f"identité de la racine trouvée dans {new or old} : ignorée")
                    where.pop(f.uid)
                    continue
                occupant = s.scalar(select(Folder).where(Folder.rel_path == new))
                if occupant is not None:
                    parked = f"\x00{occupant.id}"
                    self._parked.setdefault(parked, occupant.rel_path)
                    renames += self._move_tree(s, occupant.rel_path, parked)
                    continue
                if self._taken_below(s, old, new):
                    stats.error(f"dossier {old} : non suivi jusqu'à {new} (chemin déjà pris dans l'index)")
                    where.pop(f.uid)
                    continue
                renames += self._move_tree(s, old, new)
                if not old.startswith("\x00"):
                    stats.moved += 1
                    self.report.folders.append({"from": old, "to": new})
                    log.info("dossier suivi : %s -> %s", old or "/", new)
        for old_uid, new_uid in renames:  # miniatures : elles suivent l'identifiant de la photo, dans l'ordre
            for size in thumbs.SIZES:
                src, dst = (
                    thumbs.thumb_path(self.thumbs_root, old_uid, size),
                    thumbs.thumb_path(self.thumbs_root, new_uid, size),
                )
                if src.is_file() and not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    fsutil.replace(src, dst)

    @staticmethod
    def _taken_below(s: Session, old: str, new: str) -> bool:
        """Un chemin sous `new` est-il déjà dans l'index (hors du dossier `old` lui-même) ?"""
        below = new + "/"
        for rel in s.scalars(select(Folder.rel_path).where(Folder.rel_path > below, Folder.rel_path < new + "0")):
            if rel.startswith(below) and not (rel == old or rel.startswith(old + "/")):
                return True
        return False

    def _move_tree(self, s: Session, old: str, new: str) -> list[tuple[str, str]]:
        """Renomme dans l'index le dossier `old`, ses sous-dossiers et leurs photos (en deux temps, chemins provisoires,
        pour qu'aucun chemin ne soit pris deux fois). Rend les identifiants de photos changés (ancien, nouveau)."""
        if not old:  # la racine ne bouge pas
            return []

        def rebase(rel: str) -> str:
            return new + rel[len(old) :]

        folders = [
            (f, f.rel_path) for f in s.scalars(select(Folder)) if f.rel_path == old or f.rel_path.startswith(old + "/")
        ]
        ids = [f.id for f, _ in folders]
        photos = (
            [(p, p.rel_path, p.uid) for p in s.scalars(select(Photo).where(Photo.folder_id.in_(ids)))] if ids else []
        )
        for f, _ in folders:
            f.rel_path = f"\x00t{f.id}"
        for p, _, _ in photos:
            p.rel_path, p.uid = f"\x00t{p.id}", f"~{p.id:015d}"[-16:]
        s.flush()
        parked = new.startswith("\x00")
        for f, rel in folders:
            f.rel_path = rebase(rel)
            f.name = f.rel_path.rsplit("/", 1)[-1]
            if rel == old and not parked:  # le haut du dossier déplacé change de parent (créé au besoin)
                f.parent_id = self._folder(s, new.rsplit("/", 1)[0] if "/" in new else "", {})
        s.flush()
        renames = []
        for p, rel, uid in photos:
            p.rel_path = rebase(rel)
            p.raw_path = rebase(p.raw_path) if p.raw_path and p.raw_path.startswith(old + "/") else p.raw_path
            path = PurePosixPath(p.rel_path)
            if not parked:  # sinon l'identifiant reste provisoire : le sien va à la photo qui prend sa place
                p.uid = photo_id(path)
                p.search_text = photo_search_text(p, path)
            renames.append((uid, p.uid))
        s.flush()
        return renames

    def _apply_metas(self, metas: dict[str, folder_meta.Meta], stats: ScanStats) -> None:
        """Après le parcours : chaque dossier de l'index qui a un `.galadriel.json` prend son identité (si elle n'est
        pas déjà à un autre dossier) et ses favoris (un nom sans photo est ignoré). Les autres gardent leurs favoris."""
        where = self._unique(metas, stats) if metas else {}
        with self.db.session() as s:
            for rel, meta in sorted(metas.items()):
                folder = s.scalar(select(Folder).where(Folder.rel_path == rel))
                if folder is None:
                    continue  # dossier sans photo
                if folder.uid != meta.id and where.get(meta.id) == rel:
                    other = s.scalar(select(Folder.rel_path).where(Folder.uid == meta.id))
                    if other is None:
                        folder.uid = meta.id
                        s.flush()
                    else:
                        stats.error(f"dossier {rel or '/'} : identité déjà celle de {other or '/'}, ignorée")
                names = {
                    PurePosixPath(r).name: pid
                    for pid, r in s.execute(select(Photo.id, Photo.rel_path).where(Photo.folder_id == folder.id))
                }
                for missing in sorted(meta.favorites - set(names)):
                    log.info("favori sans photo, ignoré : %s/%s", rel, missing)
                want = {names[n] for n in meta.favorites if n in names}
                have = set(s.scalars(select(Favorite.photo_id).where(Favorite.photo_id.in_(list(names.values())))))
                for pid in want - have:
                    s.add(Favorite(photo_id=pid))
                if have - want:
                    s.execute(delete(Favorite).where(Favorite.photo_id.in_(list(have - want))))

    # --- suppressions ---

    def _origin(self, rel: str) -> str:
        """Le chemin d'origine d'une photo mise de côté par `_follow_moves`."""
        top, _, rest = rel.partition("/")
        return f"{self._parked[top]}/{rest}" if top in self._parked else rel

    def _remove_missing(self, gone: set[str], stats: ScanStats) -> None:
        """Retire de l'index les photos qui ne sont plus là : retrouvées ailleurs, ou mises à la corbeille."""
        paths = sorted(gone)
        cards: list[dict] = []
        gone_uids: list[str] = []  # dans l'index : provisoires pour les photos mises de côté
        renamed: list[str] = []
        token = None
        with self.db.session() as s:
            for i in range(0, len(paths), self.batch):
                chunk = paths[i : i + self.batch]
                photos = s.scalars(
                    select(Photo).where(Photo.rel_path.in_(chunk)).options(selectinload(Photo.tags))
                ).all()
                favorites = set(
                    s.scalars(select(Favorite.photo_id).where(Favorite.photo_id.in_([p.id for p in photos])))
                )
                for p in photos:
                    rel = self._origin(p.rel_path)
                    if twins := self._new.get((p.size, p.mtime_ns, _ext(p.rel_path))):
                        renamed.append(p.uid)
                        self.report.renamed.append({**twins.pop(0), "from": rel})
                        continue
                    gone_uids.append(p.uid)
                    cards.append(
                        {
                            "uid": photo_id(PurePosixPath(rel)),
                            "rel": rel,
                            "size": p.size,
                            "mtime_ns": p.mtime_ns,
                            "taken_at": p.taken_at.isoformat() if p.taken_at else None,
                            "precision": p.date_precision.value if p.date_precision else None,
                            "description": p.description,
                            "place": p.place,
                            "tags": sorted(t.name for t in p.tags),
                            "favorite": p.id in favorites,
                        }
                    )
                s.execute(
                    delete(Photo).where(Photo.rel_path.in_(chunk)), execution_options={"synchronize_session": False}
                )
                s.expunge_all()
            if cards and self.trash is not None:
                self.report.trash, token = self.trash.record_missing(s, cards)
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
        # Miniatures : une fois l'index à jour. Celles des disparues suivent leur fiche.
        if token is not None:
            self.trash.keep_thumbs(token, zip(gone_uids, (c["uid"] for c in cards), strict=True))
        for uid in [*renamed, *gone_uids]:
            thumbs.remove_thumbs(self.thumbs_root, uid)
        found = {p["uid"] for p in self.report.renamed}
        self.report.added = [p for p in self.report.added if p["uid"] not in found]
        self.report.missing = [{"uid": c["uid"], "rel": c["rel"]} for c in cards]
        stats.renamed, stats.removed = len(renamed), len(cards)
        stats.added -= len(renamed)
