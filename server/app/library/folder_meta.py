"""`.galadriel.json`, fichier caché de chaque dossier de la bibliothèque (homelab#509) : identité du dossier et favoris.

    {"id": "<uuid stable du dossier>", "favorites": ["<nom de fichier>", ...]}

Ce qui n'est qu'en base ne voyage pas avec les fichiers : le serveur, qui reçoit la bibliothèque publiée par GalWin
(Syncthing), ne verrait qu'une suppression suivie d'un ajout quand GalWin renomme un dossier, et perdrait ses partages
et ses favoris. Le fichier, lui, suit le dossier :

- **écrit par le moteur local seulement** (`editor`), atomiquement, d'après la base : pour tous les dossiers avant
  une publication (`sync_all`), à chaque favori posé ou retiré, et après chaque opération de `ops.py` (et son
  annulation) pour les dossiers touchés qui ont déjà ce fichier : un dossier pas encore publié n'a pas besoin
  d'identité ;
- **lu par le scan** (`scanner.py`), partout : un dossier dont l'identité est connue est renommé sur place dans l'index,
  et les favoris de la base suivent le fichier.

Incohérence (fichier illisible, identité en double, favori sans photo) : ignorée et journalisée, jamais bloquante ;
l'élément concerné est perdu. Un déplacement fait dans l'Explorateur n'est pas garanti (le fichier suit le dossier,
mais pas les photos déplacées une à une).
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import fsutil
from ..db.models import Favorite, Folder, Photo

log = logging.getLogger("galadriel.folders")

META = ".galadriel.json"
_ID = re.compile(r"^[0-9a-f]{32}$")


@dataclass
class Meta:
    id: str
    favorites: set[str] = field(default_factory=set)


def new_id() -> str:
    return uuid.uuid4().hex


def read(folder: Path) -> Meta | None:
    """Le fichier du dossier ; None s'il est absent ou illisible (journalisé)."""
    path = folder / META
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, ValueError) as e:
        log.warning("%s illisible, ignoré : %s", path, e)
        return None
    fid = raw.get("id") if isinstance(raw, dict) else None
    favorites = raw.get("favorites", []) if isinstance(raw, dict) else None
    if not isinstance(fid, str) or not _ID.match(fid) or not isinstance(favorites, list):
        log.warning("%s : contenu inattendu, ignoré", path)
        return None
    return Meta(fid, {f for f in favorites if isinstance(f, str) and f and "/" not in f and "\\" not in f})


def write(folder: Path, meta: Meta) -> bool:
    """Écrit le fichier s'il change (fichier temporaire caché, puis remplacement) ; rend vrai s'il a été écrit."""
    path = folder / META
    text = json.dumps({"id": meta.id, "favorites": sorted(meta.favorites)}, ensure_ascii=False, indent=1) + "\n"
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except (OSError, UnicodeDecodeError):
        pass
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".galadriel-meta-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        fsutil.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True


def sync(s: Session, library: Path, rels: Iterable[str], *, create: bool = True) -> int:
    """Réécrit le fichier de ces dossiers d'après la base : identité (créée au besoin, gardée en base) et favoris de
    leurs photos directes. Un dossier absent du disque ou de l'index est ignoré ; `create=False` : un dossier sans
    fichier aussi. Rend le nombre de fichiers écrits."""
    written = 0
    for rel in sorted(set(rels)):
        folder = s.scalar(select(Folder).where(Folder.rel_path == rel))
        path = library / rel if rel else library
        if folder is None or not path.is_dir():
            continue
        if not create and not (path / META).exists():
            continue
        if folder.uid is None:
            on_disk = read(path)
            taken = on_disk is not None and s.scalar(select(Folder.id).where(Folder.uid == on_disk.id))
            folder.uid = on_disk.id if on_disk is not None and not taken else new_id()
            s.flush()
        names = s.scalars(
            select(Photo.rel_path).join(Favorite, Favorite.photo_id == Photo.id).where(Photo.folder_id == folder.id)
        )
        try:
            written += write(path, Meta(folder.uid, {PurePosixPath(n).name for n in names}))
        except OSError as e:
            log.warning("%s : %s non écrit (%s)", rel or "/", META, e)
    return written


def sync_all(s: Session, library: Path) -> int:
    """Tous les dossiers de l'index : avant une publication, pour que le serveur connaisse l'identité de chacun avant
    qu'il soit renommé (homelab#508)."""
    return sync(s, library, s.scalars(select(Folder.rel_path)))
