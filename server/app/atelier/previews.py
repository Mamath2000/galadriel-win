"""Vignettes et aperçus des photos de l'atelier : générés à la demande, gardés en cache (`state/` de l'instance).

`<cache>/<id[:2]>/<id>-<extension de la source>-<taille>.<webp|jpg>`, régénérés quand la source est plus récente.
L'aperçu est dans le repère de l'original (orientation EXIF appliquée, sans rotation) : celui des coins du JSON.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import tempfile
from pathlib import Path

from PIL import Image, ImageOps

from .. import fsutil
from ..images import RAW_EXTS, load_image_ex
from ..video import is_video, poster

THUMB = 320
PREVIEW = 2000
SNEAK = 192


def _fresh(out: Path, src: Path) -> bool:
    try:
        return out.stat().st_mtime_ns >= src.stat().st_mtime_ns
    except FileNotFoundError:
        return False


def _open(src: Path, target: int, fast_raw: bool, raw: dict | None = None) -> tuple[Image.Image, str]:
    if is_video(src):
        return poster(src), "video"
    if src.suffix.lower() in RAW_EXTS:
        if fast_raw:  # vignette : l'aperçu intégré suffit, développer un RAW prend une à deux secondes
            from ..dng import embedded_preview

            img = embedded_preview(src)
            if img is not None:
                return img, "preview"
        return load_image_ex(src, raw)
    with Image.open(src) as img:
        img.draft("RGB", (target, target))  # JPEG : décodage directement à échelle réduite
        return ImageOps.exif_transpose(img).convert("RGB"), "image"


def _save(img: Image.Image, out: Path, fmt: str, **opts) -> None:
    """Écriture atomique : jamais d'image tronquée servie (deux requêtes simultanées : la dernière gagne)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=out.parent, prefix=f".{out.name}.", suffix=".tmp")
    os.close(fd)
    try:
        img.save(tmp, fmt, **opts)
        fsutil.replace(tmp, out)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def sneak_peek(src: Path) -> str | None:
    """Petite vignette en `data:` d'un fichier pas encore dans l'atelier, pour la bande de l'analyse : elle n'a ni
    identifiant ni cache. `None` si elle coûterait cher (RAW sans aperçu intégré) ou si l'image est illisible."""
    try:
        if src.suffix.lower() in RAW_EXTS:
            from ..dng import embedded_preview

            img = embedded_preview(src)
            if img is None:
                return None
        else:
            img, _ = _open(src, SNEAK, fast_raw=True)
        img.thumbnail((SNEAK, SNEAK))
        out = io.BytesIO()
        img.convert("RGB").save(out, "JPEG", quality=70)
    except Exception:  # noqa: BLE001 - décor de la barre d'avancement : jamais de quoi arrêter l'analyse
        return None
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode()


class Previews:
    def __init__(self, root: Path):
        self.root = root

    def _path(self, uid: str, src: Path, size: int, ext: str, raw: dict | None = None) -> Path:
        # Un RAW développé avec d'autres réglages est un autre aperçu : le nom les porte.
        tag = ""
        if raw and src.suffix.lower() in RAW_EXTS:
            tag = "-" + hashlib.sha1(json.dumps(raw, sort_keys=True).encode()).hexdigest()[:8]
        return self.root / uid[:2] / f"{uid}-{src.suffix.lower().lstrip('.')}{tag}-{size}.{ext}"

    def thumb(self, uid: str, src: Path) -> Path:
        """Vignette WebP de la grille et de la frise."""
        out = self._path(uid, src, THUMB, "webp")
        if not _fresh(out, src):
            img, _ = _open(src, THUMB, fast_raw=True)
            img.thumbnail((THUMB, THUMB), Image.Resampling.LANCZOS)
            _save(img, out, "WEBP", quality=75, method=4)
        return out

    def image(self, uid: str, src: Path, raw: dict | None = None) -> tuple[Path, str]:
        """Aperçu JPEG de l'écran Vérifier et source de l'image (`image`, `raw`, `raw-jxl`, `preview`) ; `raw` :
        réglages du développement d'un RAW."""
        out = self._path(uid, src, PREVIEW, "jpg", raw)
        meta = out.with_suffix(".src")
        if not (_fresh(out, src) and meta.is_file()):
            img, source = _open(src, PREVIEW, fast_raw=False, raw=raw)
            img.thumbnail((PREVIEW, PREVIEW), Image.Resampling.LANCZOS)
            _save(img, out, "JPEG", quality=88)
            meta.write_text(source, encoding="utf-8")
        return out, meta.read_text(encoding="utf-8")

    def drop(self, uid: str) -> None:
        """Supprime les vignettes et aperçus d'une photo (archivée)."""
        d = self.root / uid[:2]
        if d.is_dir():
            for p in d.glob(f"{uid}-*"):
                p.unlink(missing_ok=True)
