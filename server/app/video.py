"""Vidéos : reconnues, montrées et lues, jamais modifiées ni converties.

- Une vidéo est rangée comme une photo (atelier, bibliothèque, partages) ; ses métadonnées sont dans un XMP annexe.
- **Vidéo d'une photo animée** : celle qui a le même nom de base qu'une photo du même dossier (HEIC compris) n'est pas
  une vidéo à part ; elle suit sa photo.
- Miniature et affiche : une image de la vidéo, lue par OpenCV (qui embarque ffmpeg) ; illisible : une affiche neutre.
- La lecture est celle du navigateur : aucun réencodage, un format qu'il ne connaît pas se télécharge.
"""

from __future__ import annotations

import json
import logging
import shutil
from collections.abc import Iterable
from pathlib import Path, PurePath

from PIL import Image, ImageDraw

from . import fsutil
from .images import IMAGE_EXTS

log = logging.getLogger("galadriel.video")

MEDIA = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".3gp": "video/3gpp",
    ".avi": "video/x-msvideo",
    ".mts": "video/mp2t",
    ".m2ts": "video/mp2t",
    ".mpg": "video/mpeg",
    ".mpeg": "video/mpeg",
    ".wmv": "video/x-ms-wmv",
}
VIDEO_EXTS = set(MEDIA)
_ISO = {".mp4", ".m4v", ".mov", ".3gp"}  # suite de boîtes (taille, type) : on sait dire si le fichier est entier
_HEIC = {".heic", ".heif"}  # photo non prise en charge, mais sa vidéo reste celle d'une photo animée
_POSITION = ["-*GPS*", "-*Location*", "-*Latitude*", "-*Longitude*", "-*Coordinates*"]


def is_video(path: PurePath | str) -> bool:
    return PurePath(path).suffix.lower() in VIDEO_EXTS


def media_type(path: PurePath | str) -> str:
    return MEDIA.get(PurePath(path).suffix.lower(), "application/octet-stream")


def is_still(path: PurePath | str) -> bool:
    """Photo dont une vidéo de même nom n'est que l'animation."""
    ext = PurePath(path).suffix.lower()
    return ext in IMAGE_EXTS or ext in _HEIC


def alone(names: Iterable[str]) -> list[str]:
    """Parmi les fichiers d'un dossier, les vidéos qui ne sont pas l'animation d'une photo."""
    names = list(names)
    stills = {PurePath(n).stem.lower() for n in names if is_still(n)}
    return [n for n in names if is_video(n) and PurePath(n).stem.lower() not in stills]


def complete(path: Path) -> bool:
    """Le fichier est entier. Les formats sans structure simple (AVI, MTS…) : supposé entier s'il n'est pas vide."""
    size = path.stat().st_size
    if path.suffix.lower() not in _ISO:
        return size > 0
    found, at = False, 0
    with path.open("rb") as f:
        while at < size:
            f.seek(at)
            head = f.read(16)
            if len(head) < 8:
                break  # quelques octets de bourrage à la fin
            length, kind = int.from_bytes(head[:4], "big"), head[4:8]
            if length == 1:
                length = int.from_bytes(head[8:16], "big")
            elif length == 0:  # jusqu'à la fin du fichier
                length = size - at
            if length < 8:
                break
            if at + length > size:
                return False
            found = found or kind == b"moov"  # l'index de la vidéo : sans lui, rien ne se lit
            at += length
    return found


def poster(path: Path) -> Image.Image:
    """Une image de la vidéo, dans son sens d'affichage ; à défaut, une affiche neutre."""
    import cv2

    cap = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG)
    try:
        # à une seconde du début (la première image est souvent noire ou floue), sinon la première
        for at in (1000, 0):
            cap.set(cv2.CAP_PROP_POS_MSEC, at)
            ok, frame = cap.read()
            if ok and frame is not None:
                return Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    except cv2.error as e:
        log.warning("%s : image illisible (%s)", path.name, e)
    finally:
        cap.release()
    log.warning("%s : aucune image lisible, affiche neutre", path.name)
    img = Image.new("RGB", (1280, 720), (44, 46, 52))
    ImageDraw.Draw(img).polygon([(560, 250), (560, 470), (750, 360)], fill=(150, 154, 164))
    return img


# --- position (partages) ----------------------------------------------------------------------------------------------


class PositionKept(RuntimeError):
    """La position ne peut pas être retirée du fichier : il ne sort pas."""


def has_position(path: Path) -> bool:
    """Une position est écrite dans le fichier, y compris dans une piste de données (`-ee`)."""
    from .library.exiftool import run_once

    args = ["-json", "-ee", "-api", "largefilesupport=1", *_POSITION, str(path)]
    row = json.loads(run_once(args, timeout=600))[0]
    return any(k != "SourceFile" for k in row)


def without_position(src: Path, folder: Path, uid: str) -> Path:
    """La vidéo à servir quand un partage masque les positions : `src` si elle n'en a pas, sinon une copie sans
    métadonnées, images et son intacts, gardée dans `folder`. `PositionKept` si ce n'est pas possible."""
    from .library.exiftool import run_once

    st = src.stat()
    name = f"{uid}-{st.st_size:x}-{st.st_mtime_ns:x}-sans-position"  # une autre vidéo au même chemin : un autre nom
    clean, copy = folder / f"{name}.non", folder / f"{name}{src.suffix.lower()}"
    if clean.is_file():
        return src
    if copy.is_file():
        return copy
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob(f"{uid}-*-sans-position.*"):
        old.unlink(missing_ok=True)
    try:
        if not has_position(src):
            clean.touch()
            return src
        tmp = folder / f"{name}.tmp{src.suffix.lower()}"
        try:
            shutil.copyfile(src, tmp)
            run_once(["-q", "-m", "-overwrite_original", "-api", "largefilesupport=1", "-all=", str(tmp)], timeout=600)
            if has_position(tmp):
                raise PositionKept("sa position ne peut pas être retirée du fichier")
            fsutil.replace(tmp, copy)
        finally:
            tmp.unlink(missing_ok=True)
    except (OSError, ValueError, IndexError) as e:
        raise PositionKept(f"sa position n'a pas pu être vérifiée ({e})") from e
    except RuntimeError:
        raise
    except Exception as e:  # noqa: BLE001 - exiftool en échec (format qu'il n'écrit pas, délai) : elle ne sort pas
        raise PositionKept("sa position ne peut pas être retirée de ce format") from e
    return copy
