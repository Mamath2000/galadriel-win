"""Lecture des DNG que LibRaw ne sait pas ouvrir : « Linear Raw » compressé en JPEG XL (Samsung Galaxy S25…).

Ces fichiers sont déjà dématricés (3 composantes par pixel, 14 bits). On les décode avec tifffile + imagecodecs,
puis on applique balance des blancs de la prise de vue et matrice de couleur du DNG pour obtenir du sRGB.
Limites : les opcodes de correction (GainMap : ombrage de l'objectif) ne sont pas appliqués.
"""

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
from PIL import Image

LINEAR_RAW = 34892  # PhotometricInterpretation
TAG_COLOR_MATRIX1 = 50721
TAG_AS_SHOT_NEUTRAL = 50728
TAG_BLACK_LEVEL = 50714
TAG_WHITE_LEVEL = 50717

_XYZ_D65_TO_SRGB = np.array(
    [[3.2404542, -1.5371385, -0.4985314], [-0.9692660, 1.8760108, 0.0415560], [0.0556434, -0.2040259, 1.0572252]]
)


class DngUnsupported(Exception):
    """Le fichier n'est pas un DNG linéaire lisible par ce module."""


def _fractions(value) -> np.ndarray:
    """Tag RATIONAL : tifffile le renvoie à plat (numérateur, dénominateur, numérateur, …)."""
    v = np.asarray(value, dtype=np.float64).ravel()
    return v[0::2] / np.where(v[1::2] == 0, 1, v[1::2])


def _tag(page, code, default=None):
    t = page.tags.get(code)
    return default if t is None else t.value


def is_linear_dng(path: Path) -> bool:
    import tifffile

    try:
        with tifffile.TiffFile(str(path)) as t:
            return t.pages[0].photometric.value == LINEAR_RAW
    except Exception:  # noqa: BLE001 - pas un TIFF/DNG
        return False


def develop_linear_dng(path: Path, wb: str = "camera") -> Image.Image:
    """`wb` : `camera` (balance des blancs de la prise de vue), `daylight` (aucune) ou `auto` (moyenne grise)."""
    import tifffile

    try:
        with tifffile.TiffFile(str(path)) as t:
            page = t.pages[0]
            if page.photometric.value != LINEAR_RAW or page.samplesperpixel != 3:
                raise DngUnsupported("pas un DNG linéaire à 3 composantes")
            raw = page.asarray().astype(np.float32)
            neutral = _tag(page, TAG_AS_SHOT_NEUTRAL)
            matrix = _tag(page, TAG_COLOR_MATRIX1)
            black = _tag(page, TAG_BLACK_LEVEL, (0,))
            white = _tag(page, TAG_WHITE_LEVEL, (65535,))
            orientation = page.tags.get("Orientation")
            orientation = int(orientation.value) if orientation else 1
    except DngUnsupported:
        raise
    except Exception as e:  # noqa: BLE001 - décodage JPEG XL manquant, fichier corrompu…
        raise DngUnsupported(str(e)) from e

    black_v = float(np.mean(np.asarray(black, dtype=np.float64)))
    white_v = float(np.max(np.asarray(white, dtype=np.float64)))
    lin = np.clip((raw - black_v) / max(white_v - black_v, 1.0), 0, None)

    n = _fractions(neutral)[:3] if neutral is not None and wb == "camera" else np.ones(3)
    n = n / n[1]
    if matrix is not None:
        xyz_to_cam = _fractions(matrix)[:9].reshape(3, 3)
        cam_to_srgb = _XYZ_D65_TO_SRGB @ np.linalg.inv(xyz_to_cam) @ np.diag(n)
        cam_to_srgb /= cam_to_srgb.sum(axis=1, keepdims=True)  # le neutre de la prise de vue devient gris
    else:
        cam_to_srgb = np.eye(3)
    lin = (lin / n) @ cam_to_srgb.T.astype(np.float32)
    lin = np.clip(lin, 0, None)
    if wb == "auto":  # moyenne grise : les trois canaux ont la même moyenne
        means = lin.reshape(-1, 3).mean(axis=0)
        lin = lin * (means[1] / np.maximum(means, 1e-9)).astype(np.float32)

    # Exposition : les prises de vue sont souvent loin du niveau blanc ; le 99,5e centile devient presque blanc.
    ref = float(np.percentile(lin.max(axis=2), 99.5))
    lin = np.clip(lin / max(ref, 1e-6) * 0.97, 0, 1)
    srgb = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1 / 2.4) - 0.055)
    img = Image.fromarray((srgb * 255 + 0.5).astype(np.uint8))
    return _apply_orientation(img, orientation)


def _apply_orientation(img: Image.Image, orientation: int) -> Image.Image:
    ops = {
        2: Image.Transpose.FLIP_LEFT_RIGHT,
        3: Image.Transpose.ROTATE_180,
        4: Image.Transpose.FLIP_TOP_BOTTOM,
        5: Image.Transpose.TRANSPOSE,
        6: Image.Transpose.ROTATE_270,
        7: Image.Transpose.TRANSVERSE,
        8: Image.Transpose.ROTATE_90,
    }
    return img.transpose(ops[orientation]) if orientation in ops else img


def embedded_preview(path: Path) -> Image.Image | None:
    """Aperçu JPEG intégré (SubIFD), à défaut de pouvoir développer le RAW."""

    from .library.exiftool import run_once

    try:
        out = run_once(["-b", "-PreviewImage", str(path)])
        if not out:
            out = run_once(["-b", "-JpgFromRaw", str(path)])
        if not out:
            return None
        from PIL import ImageOps

        with Image.open(io.BytesIO(out)) as im:
            return ImageOps.exif_transpose(im).convert("RGB")
    except Exception:  # noqa: BLE001
        return None
