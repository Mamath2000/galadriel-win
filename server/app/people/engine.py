"""Détection (YuNet) et empreinte (SFace) des visages, par OpenCV, sur le processeur : aucune photo ne quitte le PC.

Seul accès à Internet : les deux modèles, téléchargés au premier usage et vérifiés par leur empreinte SHA-256.
"""

from __future__ import annotations

import hashlib
import io
import os
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

from .. import fsutil
from ..images import RAW_EXTS, load_image

MAX_SIDE = 1600  # côté le plus long analysé
MIN_FACE = 40  # pixels, dans l'image analysée
SCORE = 0.8  # certitude minimale qu'il s'agit d'un visage
CROP = 160
HF = "https://huggingface.co/opencv"
YUNET = (
    f"{HF}/face_detection_yunet/resolve/main/face_detection_yunet_2023mar.onnx",
    "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
)
SFACE = (
    f"{HF}/face_recognition_sface/resolve/main/face_recognition_sface_2021dec.onnx",
    "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
)


TURNS = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180, 270: cv2.ROTATE_90_COUNTERCLOCKWISE}


class ModelError(RuntimeError):
    """Modèle impossible à télécharger, ou fichier inattendu."""


@dataclass(frozen=True)
class Found:
    """Un visage : cadre normalisé (0..1, image redressée), certitude, empreinte de longueur 1, vignette JPEG."""

    box: tuple[float, float, float, float]
    score: float
    vector: np.ndarray
    crop: bytes


def model(source: tuple[str, str], folder: Path) -> np.ndarray:
    """Contenu du modèle, téléchargé au besoin ; un fichier dont l'empreinte est fausse n'est jamais utilisé."""
    url, sha = source
    path = folder / url.rsplit("/", 1)[-1]
    if path.is_file():
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() == sha:
            return np.frombuffer(data, np.uint8)
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            data = r.read()
    except OSError as e:
        raise ModelError(f"modèle de reconnaissance non téléchargé ({e}) : vérifier la connexion à Internet") from e
    if hashlib.sha256(data).hexdigest() != sha:
        raise ModelError(f"{path.name} : fichier téléchargé inattendu, refusé")
    folder.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_bytes(data)
    fsutil.replace(tmp, path)
    return np.frombuffer(data, np.uint8)


class Engine:
    """Les deux réseaux, chargés une fois par analyse. Un seul fil à la fois."""

    def __init__(self, models: Path):
        # Par leur contenu : OpenCV n'ouvre pas un chemin accentué sous Windows.
        none = np.zeros(0, np.uint8)
        self._det = cv2.FaceDetectorYN.create("onnx", model(YUNET, models), none, (320, 320), SCORE, 0.3, 500)
        self._rec = cv2.FaceRecognizerSF.create("onnx", model(SFACE, models), none)

    def faces(self, path: Path, rotate: int = 0) -> list[Found]:
        """`rotate` : sens donné à la photo dans l'atelier (0, 90, 180, 270) ; les cadres restent dans le repère de
        l'original, les vignettes sont à l'endroit."""
        img = _load(path)
        if rotate:
            img = cv2.rotate(img, TURNS[rotate])
        h, w = img.shape[:2]
        self._det.setInputSize((w, h))
        rows = self._det.detect(img)[1]
        out = []
        for row in rows if rows is not None else []:
            x, y, bw, bh = (float(v) for v in row[:4])
            if min(bw, bh) < MIN_FACE:
                continue
            vec = self._rec.feature(self._rec.alignCrop(img, row)).ravel().astype(np.float32)
            norm = float(np.linalg.norm(vec))
            if not norm:
                continue
            box = (x / w, y / h, bw / w, bh / h)
            out.append(Found(unrotated(box, rotate), float(row[14]), vec / norm, crop(img, box)))
        return out


def unrotated(box: tuple[float, float, float, float], rotate: int) -> tuple[float, float, float, float]:
    """Cadre trouvé dans l'image tournée de `rotate` degrés (sens horaire), ramené au repère de l'original."""
    x, y, w, h = box
    return {0: box, 90: (y, 1 - x - w, h, w), 180: (1 - x - w, 1 - y - h, w, h), 270: (1 - y - h, x, h, w)}[rotate]


def reoriented(box: tuple[float, float, float, float], old: int, new: int) -> tuple[float, float, float, float]:
    """Cadre d'une image redressée selon l'orientation EXIF `old`, dans la même image redressée selon `new`."""

    def upright(u: float, v: float, orientation: int) -> tuple[float, float]:
        u, v = (v, u) if orientation >= 5 else (u, v)  # 5 à 8 : largeur et hauteur échangées
        return (1 - u if orientation in (2, 3, 6, 7) else u), (1 - v if orientation in (3, 4, 7, 8) else v)

    back = {6: 8, 8: 6}.get(old, old)  # les autres sont leur propre inverse
    x, y, w, h = box
    (ax, ay), (bx, by) = (upright(*upright(px, py, back), new) for px, py in ((x, y), (x + w, y + h)))
    return min(ax, bx), min(ay, by), abs(bx - ax), abs(by - ay)


def _load(path: Path, orientation: int | None = None) -> np.ndarray:
    """Image BGR redressée, réduite à MAX_SIDE. `orientation` : celle à appliquer au lieu de celle du fichier."""
    if path.suffix.lower() in RAW_EXTS:
        img = load_image(path)
    else:
        with Image.open(path) as f:
            f.draft("RGB", (MAX_SIDE, MAX_SIDE))  # JPEG : décodage déjà réduit, bien plus rapide
            if orientation is not None:
                f.getexif()[0x0112] = orientation
            img = ImageOps.exif_transpose(f).convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
    return cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)


def crop(img: np.ndarray, box: tuple[float, float, float, float]) -> bytes:
    """Le visage avec une marge, carré, en JPEG."""
    h, w = img.shape[:2]
    x, y, bw, bh = box[0] * w, box[1] * h, box[2] * w, box[3] * h
    half = max(bw, bh) * 0.7
    cx, cy = x + bw / 2, y + bh / 2
    x0, x1 = max(0, round(cx - half)), min(w, round(cx + half))
    y0, y1 = max(0, round(cy - half)), min(h, round(cy + half))
    part = img[y0 : max(y1, y0 + 1), x0 : max(x1, x0 + 1)]
    face = ImageOps.fit(Image.fromarray(cv2.cvtColor(part, cv2.COLOR_BGR2RGB)), (CROP, CROP), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    face.save(out, "JPEG", quality=85)
    return out.getvalue()


def recrop(path: Path, box: tuple[float, float, float, float], orientation: int) -> bytes:
    """Refait une vignette d'après la photo, telle qu'elle était orientée à l'analyse."""
    return crop(_load(path, orientation), box)


def fingerprint(path: Path) -> tuple[str, int]:
    """Empreinte de l'image seule, et son orientation EXIF. Écrire un tag ou renommer le fichier ne change pas
    l'empreinte : une photo déplacée est reconnue, une photo taguée n'est pas analysée une seconde fois."""
    if path.suffix.lower() in RAW_EXTS:  # jamais modifié par Galadriel (XMP annexe)
        with path.open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest(), 1
    with Image.open(path) as img:
        orientation = int(img.getexif().get(0x0112, 1) or 1)
        if img.format in ("JPEG", "MPO"):
            start = _scan_start(path)
            if start:
                digest = hashlib.sha256(f"{img.size}".encode())
                with path.open("rb") as f:
                    f.seek(start)
                    left = os.path.getsize(path) - start
                    while left > 0 and (block := f.read(min(1 << 20, left))):
                        digest.update(block)
                        left -= len(block)
                return digest.hexdigest(), orientation
        return hashlib.sha256(f"{img.size}{img.mode}".encode() + img.tobytes()).hexdigest(), orientation


def _scan_start(path: Path) -> int:
    """Position des données d'image d'un JPEG (premier marqueur SOS), après tous les blocs de métadonnées ; 0 sinon."""
    with path.open("rb") as f:
        if f.read(2) != b"\xff\xd8":
            return 0
        while True:
            head = f.read(2)
            while len(head) == 2 and head == b"\xff\xff":  # octets de remplissage
                f.seek(-1, os.SEEK_CUR)
                head = f.read(2)
            if len(head) < 2 or head[0] != 0xFF:
                return 0
            if head[1] == 0xDA:
                return f.tell()
            size = int.from_bytes(f.read(2), "big")
            if size < 2:
                return 0
            f.seek(size - 2, os.SEEK_CUR)


# Remplacé par les tests, qui n'ont pas les modèles.
load: Callable[[Path], Engine] = Engine
