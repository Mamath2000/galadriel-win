"""Empreinte d'une photo (SSCD, détection de copies), par OpenCV, sur le processeur : aucune photo ne quitte le PC.

Deux photos se ressemblent quand le produit de leurs empreintes approche 1. L'empreinte résiste au recadrage, à la
rotation, au noir et blanc et à une seconde numérisation du même tirage.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from ..images import RAW_EXTS, load_image
from ..people.engine import model

SIDE = 320
FLAT = 4.0  # écart-type des gris sous lequel l'image est unie : elle ressemblerait à toutes les images unies
# Poids de Meta (licence MIT) convertis en ONNX, à une révision fixe ; le contenu est vérifié par son SHA-256.
SSCD = (
    "https://huggingface.co/chadloder/sscd-onnx/resolve/9dbf06ea45677a87eec0222520fefa6c146872df/"
    "sscd_disc_mixup_fp32.onnx",
    "c3c0732a3113bf29858902431e3fdbf054687e3c6ad621954775797dfc9d656a",
)
_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
_STD = np.array([0.229, 0.224, 0.225], np.float32)


class Engine:
    """Le réseau, chargé une fois par analyse. Un seul fil à la fois."""

    def __init__(self, models: Path):
        # Par son contenu : OpenCV n'ouvre pas un chemin accentué sous Windows.
        self._net = cv2.dnn.readNetFromONNX(model(SSCD, models))

    def vector(self, path: Path) -> np.ndarray | None:
        """Empreinte de longueur 1 (512 nombres) ; None pour une image unie, qui n'en a pas d'utile."""
        img = _load(path)
        if float(np.asarray(img.convert("L"), np.float32).std()) < FLAT:
            return None
        x = (np.asarray(img, np.float32) / 255 - _MEAN) / _STD
        self._net.setInput(x.transpose(2, 0, 1)[None])
        v = self._net.forward().ravel().astype(np.float32)
        norm = float(np.linalg.norm(v))
        return v / norm if np.isfinite(norm) and norm else None


def _load(path: Path) -> Image.Image:
    """Image redressée, ramenée à un carré sans garder ses proportions : ce que le réseau attend. Réduction par Pillow :
    celle d'OpenCV, sans lissage, change l'empreinte."""
    if path.suffix.lower() in RAW_EXTS:
        img = load_image(path)
    else:
        with Image.open(path) as f:
            f.draft("RGB", (SIDE, SIDE))  # JPEG : décodage déjà réduit, bien plus rapide
            img = ImageOps.exif_transpose(f).convert("RGB")
    return img.resize((SIDE, SIDE), Image.Resampling.BILINEAR)


# Remplacé par les tests, qui n'ont pas le modèle.
load: Callable[[Path], Engine] = Engine
