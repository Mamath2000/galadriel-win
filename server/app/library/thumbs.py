"""Miniatures préparées à l'avance : `thumbs/<uid[:2]>/<uid>-<taille>.webp`, orientation EXIF appliquée.

WebP plutôt que JPEG : deux fois plus léger à qualité égale sur des scans (grain), ~4 Go pour 48 000 photos.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageOps

from .. import fsutil
from ..images import RAW_EXTS, load_image
from ..video import is_video, poster

# Grille (Explorer, chronologie) et visionneuse sur petit écran ; l'image complète est servie à part.
SIZES = (320, 1280)
QUALITY = 75


def thumb_path(root: Path, uid: str, size: int) -> Path:
    return root / uid[:2] / f"{uid}-{size}.webp"


def has_thumbs(root: Path, uid: str) -> bool:
    return all(thumb_path(root, uid, s).exists() for s in SIZES)


def _open(src: Path, target: int) -> Image.Image:
    if is_video(src):
        return poster(src)
    if src.suffix.lower() in RAW_EXTS:
        return load_image(src)
    with Image.open(src) as img:
        # JPEG : décodage directement à une échelle réduite (1/2, 1/4, 1/8), bien plus rapide.
        img.draft("RGB", (target, target))
        return ImageOps.exif_transpose(img).convert("RGB")


def make_thumbs(src: Path, root: Path, uid: str) -> None:
    """Écrit toutes les tailles (écriture atomique : jamais de miniature tronquée servie)."""
    img = _open(src, max(SIZES))
    for size in sorted(SIZES, reverse=True):
        img.thumbnail((size, size), Image.Resampling.LANCZOS)
        out = thumb_path(root, uid, size)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp")
        img.save(tmp, "WEBP", quality=QUALITY, method=4)
        fsutil.replace(tmp, out)


def remove_thumbs(root: Path, uid: str) -> None:
    for s in SIZES:
        thumb_path(root, uid, s).unlink(missing_ok=True)
