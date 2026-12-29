"""Prise de vue d'une photo de l'atelier, lue dans son EXIF : date, coordonnées GPS, orientation.

Sert aux photos du téléphone (homelab#415) : ordre du lot par date de prise de vue, date du groupe proposée, GPS de la
photo qui prime sur le lieu du groupe, rotation par l'orientation seule. Lecture par lots avec un seul exiftool, gardée
en mémoire tant que le fichier ne change pas.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ..db.models import DatePrecision
from ..library import dates
from ..library.exiftool import ExifTool
from .files import PhotoEntry
from .groups import PartialDate

CHUNK = 100  # photos lues par appel à exiftool


@dataclass(frozen=True)
class Shot:
    taken: datetime | None = None  # date et heure de prise de vue (EXIF), heure locale
    precise: bool = False  # vraie date et heure (sinon : EXIF d'une date partielle, année ou mois)
    lat: float | None = None
    lon: float | None = None
    orientation: int = 1  # EXIF, 1 à 8
    camera: str | None = None  # marque et modèle de l'appareil
    width: int | None = None  # dimensions de l'image, en pixels
    height: int | None = None

    @property
    def has_gps(self) -> bool:
        return self.lat is not None and self.lon is not None

    @property
    def day(self) -> PartialDate | None:
        """Date de prise de vue au jour près ; au mois ou à l'année pour l'EXIF d'une date partielle."""
        t = self.taken
        if t is None or not 1800 <= t.year <= 2100:
            return None
        if self.precise:
            return PartialDate(year=t.year, month=t.month, day=t.day)
        return PartialDate(year=t.year, month=t.month if t.month > 1 else None)  # `dates.parse_exif`


def parse(meta: dict) -> Shot:
    taken, precise = None, False
    if got := dates.shot_at(meta):
        taken, precise = got[0], got[1] is DatePrecision.TIME
    try:
        lat, lon = float(meta["Composite:GPSLatitude"]), float(meta["Composite:GPSLongitude"])
    except (KeyError, TypeError, ValueError):
        lat = lon = None
    try:
        orientation = int(meta.get("EXIF:Orientation") or 1)
    except (TypeError, ValueError):
        orientation = 1
    return Shot(taken, precise, lat, lon, orientation if 1 <= orientation <= 8 else 1, _camera(meta), *_size(meta))


def _camera(meta: dict) -> str | None:
    """« Samsung SM-S931B » : la marque n'est pas répétée quand le modèle la contient déjà (« Canon EOS 5D »)."""
    make, model = (str(meta.get(f"EXIF:{t}") or meta.get(f"QuickTime:{t}") or "").strip() for t in ("Make", "Model"))
    if make and model.lower().startswith(make.lower().split()[0]):
        return model
    return " ".join(x for x in (make.title() if make.isupper() else make, model) if x) or None


def _size(meta: dict) -> tuple[int | None, int | None]:
    try:
        w, h = (int(float(x)) for x in str(meta["Composite:ImageSize"]).replace("x", " ").split())
    except (KeyError, ValueError, TypeError):
        return None, None
    if meta.get("Composite:Rotation") in (90, 270):  # vidéo tenue en portrait
        w, h = h, w
    return (w, h) if w > 0 and h > 0 else (None, None)


def source_of(entry: PhotoEntry) -> Path:
    """Fichier dont on lit l'EXIF : le JPEG s'il y en a un, sinon le RAW."""
    return entry.jpeg or entry.raw_file or entry.images[0]


class Shots:
    def __init__(self, exiftool: str = "exiftool"):
        self.exiftool = exiftool
        self._cache: dict[tuple[str, int, int], Shot] = {}
        self._lock = threading.Lock()

    def get(self, entries: list[PhotoEntry], progress: Callable[[int, int], None] | None = None) -> dict[str, Shot]:
        """Prise de vue de chaque photo, par identifiant ; `Shot()` vide si l'EXIF est illisible ou exiftool absent.
        `progress(lues, à lire)` : par paquets de `CHUNK` photos (homelab#475)."""
        files = {e.id: (source_of(e), e.stamps.get(source_of(e).name)) for e in entries}  # pas de `stat` (homelab#479)
        got = self._read(list(files.values()), progress)
        return {uid: got[path] for uid, (path, _) in files.items() if path in got}

    def of_files(self, paths: list[Path], progress: Callable[[int, int], None] | None = None) -> dict[Path, Shot]:
        """Prise de vue de fichiers hors de l'atelier (boîte d'arrivée, homelab#480) ; absent : fichier disparu."""
        return self._read([(p, None) for p in paths], progress)

    def _read(
        self, files: list[tuple[Path, tuple[int, int] | None]], progress: Callable[[int, int], None] | None
    ) -> dict[Path, Shot]:
        """`files` : chemin et (taille, date de modification en ns) s'ils sont déjà connus."""
        keys: dict[Path, tuple[str, int, int]] = {}
        missing: list[Path] = []
        with self._lock:
            for path, stamp in files:
                if stamp is None:
                    try:
                        st = path.stat()
                    except OSError:
                        continue
                    stamp = (st.st_size, st.st_mtime_ns)
                key = (str(path), *stamp)
                keys[path] = key
                if key not in self._cache:
                    missing.append(path)
        if missing:
            try:
                rows = []
                with ExifTool(self.exiftool) as et:
                    for i in range(0, len(missing), CHUNK):
                        rows += et.read(missing[i : i + CHUNK])
                        if progress:
                            progress(len(rows), len(missing))
            except (OSError, RuntimeError):
                rows = [{} for _ in missing]
            with self._lock:
                for path, row in zip(missing, rows, strict=True):
                    self._cache[keys[path]] = parse(row)
        with self._lock:
            return {path: self._cache.get(k, Shot()) for path, k in keys.items()}
