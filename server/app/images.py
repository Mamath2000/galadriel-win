"""Lecture des images (JPEG/PNG/HEIC... et RAW DNG) et traitement géométrique."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

RAW_EXTS = {".dng", ".cr2", ".cr3", ".nef", ".arw", ".orf", ".rw2"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"} | RAW_EXTS


def is_supported(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_EXTS


def _samsung_trailer(data: bytes) -> int:
    """Début du bloc ajouté par les téléphones Samsung après l'image (`SEFH … SEFT`), sinon la fin du fichier."""
    end = len(data)
    if data[-4:] != b"SEFT":
        return end
    head = end - 8 - int.from_bytes(data[-8:-4], "little")
    if head < 0 or data[head : head + 4] != b"SEFH":
        return end
    count = int.from_bytes(data[head + 8 : head + 12], "little")
    # Entrées de 12 octets : type, recul du bloc depuis `SEFH`, taille.
    if not count or head + 12 + 12 * count > end - 8:
        return end
    back = max(int.from_bytes(data[head + 16 + 12 * i : head + 20 + 12 * i], "little") for i in range(count))
    return head - back if back <= head else end


def add_missing_jpeg_end(data: bytes) -> bytes | None:
    """JPEG complété de son marqueur de fin (EOI), sinon `None` s'il l'a déjà ou n'est pas un JPEG lisible.

    Certains panoramas Samsung n'en ont pas : ils s'affichent, mais exiftool refuse d'y écrire. L'image n'est pas
    ré-encodée. À l'appelant de vérifier d'abord que l'image est entière."""
    if data[:2] != b"\xff\xd8":
        return None
    pos = 2
    while data[pos : pos + 1] == b"\xff" and pos + 4 <= len(data):
        marker = data[pos + 1]
        if marker == 0xFF:  # octet de remplissage
            pos += 1
            continue
        pos += 2 + int.from_bytes(data[pos + 2 : pos + 4], "big")
        if marker == 0xDA:  # données de l'image : un EOI trouvé avant serait celui d'une miniature
            if data.find(b"\xff\xd9", pos) >= 0:
                return None
            end = max(_samsung_trailer(data), pos)
            return data[:end] + b"\xff\xd9" + data[end:]
    return None


RAW_WB = ("camera", "auto", "daylight")
RAW_EV_MAX = 3.0


def apply_exposure(img: Image.Image, ev: float) -> Image.Image:
    """Exposition en vues (EV) appliquée en lumière linéaire : +1 EV double la lumière, les hautes lumières écrêtent."""
    if not ev:
        return img
    x = np.arange(256, dtype=np.float64) / 255
    lin = np.where(x <= 0.04045, x / 12.92, ((x + 0.055) / 1.055) ** 2.4) * 2.0**ev
    lin = np.clip(lin, 0, 1)
    enc = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1 / 2.4) - 0.055)
    lut = np.clip(enc * 255 + 0.5, 0, 255).astype(np.uint8)
    return Image.fromarray(lut[np.asarray(img.convert("RGB"))])


def load_image_ex(path: Path, raw: dict | None = None) -> tuple[Image.Image, str]:
    """Charge une image en RGB, orientation appliquée, et dit d'où elle vient.

    Source : `image` (JPEG, PNG…), `raw` (LibRaw), `raw-jxl` (DNG linéaire JPEG XL, ex. Galaxy S25)
    ou `preview` (aperçu JPEG intégré, faute de pouvoir développer le RAW : réglages sans effet).

    `raw` : réglages du développement d'un RAW (homelab#388), sans effet sur une image ordinaire :
    `wb` (`camera` : balance des blancs de la prise de vue, `auto`, `daylight`) et `exposure` (EV, -3 à +3).
    """
    settings = raw or {}
    wb = settings.get("wb", "camera")
    ev = float(settings.get("exposure", 0) or 0)
    if path.suffix.lower() not in RAW_EXTS:
        with Image.open(path) as img:
            return ImageOps.exif_transpose(img).convert("RGB"), "image"
    try:
        import rawpy

        with rawpy.imread(str(path)) as rp:
            rgb = rp.postprocess(
                use_camera_wb=wb == "camera", use_auto_wb=wb == "auto", no_auto_bright=False, output_bps=8
            )
        return apply_exposure(Image.fromarray(rgb), ev), "raw"
    except Exception as raw_error:  # noqa: BLE001 - LibRaw refuse certains DNG (JPEG XL)
        from . import dng

        if dng.is_linear_dng(path):
            try:
                return apply_exposure(dng.develop_linear_dng(path, wb), ev), "raw-jxl"
            except dng.DngUnsupported:
                pass
        preview = dng.embedded_preview(path)
        if preview is None:
            raise RuntimeError(f"RAW illisible : {raw_error}") from raw_error
        return preview, "preview"


def load_image(path: Path) -> Image.Image:
    return load_image_ex(path)[0]


def order_corners(pts: np.ndarray) -> np.ndarray:
    """Ordonne 4 points en haut-gauche, haut-droite, bas-droite, bas-gauche."""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]], dtype=np.float32)


def warp_quad(img: Image.Image, corners: list[tuple[float, float]]) -> Image.Image:
    """Redresse le quadrilatère `corners` (coordonnées normalisées 0..1, ordre HG, HD, BD, BG)."""
    w, h = img.size
    src = order_corners(np.array(corners) * np.array([w, h], dtype=np.float32))
    if (
        np.ptp(src[[0, 3], 0]) < 1.5
        and np.ptp(src[[1, 2], 0]) < 1.5
        and np.ptp(src[[0, 1], 1]) < 1.5
        and np.ptp(src[[2, 3], 1]) < 1.5
    ):
        # rectangle droit : simple recadrage, sans rééchantillonnage
        left, right = int(round(src[[0, 3], 0].mean())), int(round(src[[1, 2], 0].mean()))
        top, bottom = int(round(src[[0, 1], 1].mean())), int(round(src[[2, 3], 1].mean()))
        if right > left and bottom > top:
            return img.crop((left, top, right, bottom))
    top = np.linalg.norm(src[1] - src[0])
    bottom = np.linalg.norm(src[2] - src[3])
    left = np.linalg.norm(src[3] - src[0])
    right = np.linalg.norm(src[2] - src[1])
    out_w = max(int(round(max(top, bottom))), 1)
    out_h = max(int(round(max(left, right))), 1)
    dst = np.array([[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]], dtype=np.float32)
    matrix = cv2.getPerspectiveTransform(src, dst)
    warped = cv2.warpPerspective(np.asarray(img), matrix, (out_w, out_h), flags=cv2.INTER_CUBIC)
    return Image.fromarray(warped)


DETECT_MODES = ("auto", "paper", "slide")


def rotate_image(img: Image.Image, degrees: int) -> Image.Image:
    """Pivote dans le sens des aiguilles d'une montre (0, 90, 180 ou 270)."""
    ops = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}
    if degrees % 360 not in (0, 90, 180, 270):
        raise ValueError("rotation : 0, 90, 180 ou 270")
    return img.transpose(ops[degrees % 360]) if degrees % 360 else img


def orientation_for(base: int, rotate: int, flip: bool) -> int:
    """Orientation EXIF (1 à 8) à écrire pour qu'un fichier d'orientation `base` s'affiche tourné de `rotate` degrés
    (sens horaire) puis, si `flip`, en miroir horizontal : la rotation sans toucher aux pixels."""
    from .dng import _apply_orientation

    probe = Image.new("L", (3, 2))  # asymétrique : une seule orientation redonne le même résultat
    probe.putdata([10, 20, 30, 40, 50, 60])
    want = rotate_image(_apply_orientation(probe, base), rotate)
    if flip:
        want = ImageOps.mirror(want)
    for o in range(1, 9):
        got = _apply_orientation(probe, o)
        if got.size == want.size and got.tobytes() == want.tobytes():
            return o
    raise ValueError("orientation introuvable")  # inatteignable : les 8 orientations couvrent les 8 cas


def _small_gray(img: Image.Image) -> np.ndarray:
    arr = np.asarray(img.convert("L"))
    scale = 800 / max(arr.shape)
    return cv2.resize(arr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else arr


def _normalized(quad: np.ndarray, shape: tuple[int, int]) -> list[tuple[float, float]]:
    h, w = shape
    ordered = order_corners(quad) / np.array([w, h], dtype=np.float32)
    return [(float(x), float(y)) for x, y in np.clip(ordered, 0, 1)]


def _detect_paper(gray: np.ndarray) -> list[tuple[float, float]] | None:
    """Tirage papier : plus grand quadrilatère convexe trouvé par les contours."""
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blur, 40, 120)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=2)
    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best, best_area = None, 0.0
    total = gray.shape[0] * gray.shape[1]
    for c in contours:
        area = cv2.contourArea(c)
        if area < total * 0.1 or area <= best_area:
            continue
        approx = cv2.approxPolyDP(c, 0.02 * cv2.arcLength(c, True), True)
        if len(approx) == 4 and cv2.isContourConvex(approx):
            best, best_area = approx, area
    return None if best is None else _normalized(best.reshape(4, 2), gray.shape)


def _detect_slide(gray: np.ndarray) -> list[tuple[float, float]] | None:
    """Diapositive : image claire dans un cadre noir. Seuil de luminosité, puis enveloppe convexe de la zone claire."""
    blur = cv2.GaussianBlur(gray, (9, 9), 0)
    otsu, _ = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    threshold = max(otsu * 0.45, 12)
    if float((blur <= threshold).mean()) < 0.05:  # pas de cadre sombre : rien à détourer
        return None
    mask = (blur > threshold).astype(np.uint8) * 255
    edge = max(2, round(min(gray.shape) * 0.02))  # halos de lumière au bord de la prise de vue
    mask[:edge], mask[-edge:], mask[:, :edge], mask[:, -edge:] = 0, 0, 0, 0
    k = max(3, round(max(gray.shape) * 0.03))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((max(3, k // 2),) * 2, np.uint8))
    # Sur un support la diapositive est face à l'appareil : on cherche un rectangle droit (pas de perspective).
    # Ses bords sont les premières lignes / colonnes dont la moitié au moins est claire, ce qui ignore les
    # coins mordus par un halo ou un fond sombre.
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return None
    x, y, w, h = cv2.boundingRect(cv2.convexHull(max(contours, key=cv2.contourArea)))
    region = mask[y : y + h, x : x + w] > 0
    rows = np.flatnonzero(region.mean(axis=1) >= 0.3)
    cols = np.flatnonzero(region.mean(axis=0) >= 0.3)
    if rows.size == 0 or cols.size == 0:
        return None
    top, bottom, left, right = y + rows[0], y + rows[-1] + 1, x + cols[0], x + cols[-1] + 1
    fraction = (bottom - top) * (right - left) / (gray.shape[0] * gray.shape[1])
    if not 0.2 < fraction < 0.99:
        return None
    quad = np.array([[left, top], [right, top], [right, bottom], [left, bottom]], dtype=np.float32)
    return _normalized(quad, gray.shape)


def looks_like_slide(gray: np.ndarray) -> bool:
    """Cadre noir autour d'une image beaucoup plus claire (anneau extérieur sombre)."""
    h, w = gray.shape
    m = max(2, round(min(h, w) * 0.04))
    ring = np.concatenate([gray[:m].ravel(), gray[-m:].ravel(), gray[:, :m].ravel(), gray[:, -m:].ravel()])
    center = gray[h // 4 : 3 * h // 4, w // 4 : 3 * w // 4]
    return float(ring.mean()) < 45 and float(ring.mean()) < 0.6 * float(center.mean())


def detect_corners(img: Image.Image, mode: str = "auto") -> list[tuple[float, float]] | None:
    """Détecte les 4 coins de la photo (normalisés, HG, HD, BD, BG), ou None si rien de convaincant.

    `mode` : `paper` (tirage), `slide` (diapositive, cadre noir) ou `auto` (choisi d'après l'anneau extérieur ;
    en cas d'échec, l'autre méthode est essayée).
    """
    if mode not in DETECT_MODES:
        raise ValueError(f"mode de détection inconnu : {mode}")
    gray = _small_gray(img)
    if mode == "paper":
        return _detect_paper(gray)
    if mode == "slide":
        return _detect_slide(gray)
    order = (_detect_slide, _detect_paper) if looks_like_slide(gray) else (_detect_paper, _detect_slide)
    for fn in order:
        found = fn(gray)
        if found:
            return found
    return None
