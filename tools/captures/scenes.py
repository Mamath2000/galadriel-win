"""Photos fictives des captures : paysages et personnages dessinés, vieillis selon l'époque. Aucune vraie photo.

`photo()` rend l'image et le cadre de chaque visage (normalisé), que `demo.py` donne à la place du moteur de
reconnaissance : il ne trouverait rien sur un dessin.
"""

# ruff: noqa: E501
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageOps

Box = tuple[float, float, float, float]
RGB = tuple[int, int, int]


@dataclass(frozen=True)
class Person:
    skin: RGB
    hair: RGB
    style: str  # short | long | bun | bald | curly
    top: RGB
    glasses: bool = False
    beard: bool = False


# Les mêmes personnages d'une photo à l'autre : l'écran Personnes montre des groupes qui ont un sens.
PEOPLE = {
    "Jeanne": Person((241, 205, 178), (120, 74, 44), "bun", (176, 58, 66)),
    "Henri": Person((232, 190, 158), (62, 48, 40), "short", (58, 84, 122), beard=True),
    "Claire": Person((245, 212, 186), (196, 138, 66), "long", (72, 134, 118)),
    "Paul": Person((236, 196, 166), (88, 58, 38), "curly", (214, 148, 58)),
    "Lucie": Person((244, 210, 186), (52, 38, 34), "long", (128, 92, 156), glasses=True),
    "Nora": Person((190, 138, 104), (32, 26, 26), "curly", (222, 112, 96)),
}
NO_ONE = Person((238, 200, 172), (140, 132, 126), "bald", (112, 118, 108), glasses=True)


@dataclass
class Shot:
    """Une photo à dessiner. `who` : personnages, de gauche à droite."""

    scene: str
    seed: int
    who: list[str] = field(default_factory=list)
    look: str = "modern"  # bw | faded | warm | modern
    size: tuple[int, int] = (1500, 1000)


def _mix(a: RGB, b: RGB, t: float) -> RGB:
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b, strict=True))  # type: ignore[return-value]


def _sky(size: tuple[int, int], top: RGB, bottom: RGB) -> Image.Image:
    t = np.linspace(0, 1, size[1], dtype=np.float32)[:, None, None]
    rows = np.array(top, np.float32) * (1 - t) + np.array(bottom, np.float32) * t
    return Image.fromarray(np.broadcast_to(rows, (size[1], size[0], 3)).astype(np.uint8), "RGB")


def _ridge(d: ImageDraw.ImageDraw, rnd: random.Random, w: int, h: int, base: float, amp: float, color: RGB, rough=1.0):
    """Une ligne de crête (collines, montagnes, dunes) remplie jusqu'en bas."""
    waves = [(rnd.uniform(0.6, 1.4) * k, rnd.uniform(0, 6.3), amp / k**rough) for k in (1, 2, 4, 8, 16)]
    pts = [
        (x, h * (base - sum(a * math.sin(f * x / w * 6.3 + p) for f, p, a in waves)))
        for x in range(0, w + 8, max(4, w // 300))
    ]
    d.polygon([*pts, (w + 8, h), (0, h)], fill=color)
    return pts


def _soft(img: Image.Image, draw, blur: float, alpha: int = 255) -> None:
    """Dessine sur un calque flou : nuages, soleil, ombres."""
    layer = Image.new("L", img.size, 0)
    color = draw(ImageDraw.Draw(layer))
    layer = layer.filter(ImageFilter.GaussianBlur(blur)).point(lambda v: v * alpha // 255)
    img.paste(Image.new("RGB", img.size, color), (0, 0), layer)


def _clouds(img: Image.Image, rnd: random.Random, n: int = 4) -> None:
    w, h = img.size

    def draw(d):
        for _ in range(n):
            x, y, s = rnd.uniform(0, w), rnd.uniform(0.04, 0.26) * h, rnd.uniform(0.05, 0.11) * w
            for i in range(6):
                r = s * rnd.uniform(0.25, 0.5)
                cx, cy = x + (i - 3) * s * 0.42, y + rnd.uniform(-0.1, 0.1) * s
                d.ellipse((cx - r * 1.5, cy - r * 0.7, cx + r * 1.5, cy + r * 0.7), fill=230)
        return (255, 252, 246)

    _soft(img, draw, w * 0.006, 215)


def _sun(img: Image.Image, x: float, y: float, r: float, color: RGB = (255, 238, 190)) -> None:
    w, h = img.size
    for scale, alpha in ((3.2, 90), (1.7, 120), (1.0, 255)):

        def draw(d, k=scale):
            d.ellipse((x * w - r * w * k, y * h - r * w * k, x * w + r * w * k, y * h + r * w * k), fill=255)
            return color

        _soft(img, draw, w * r * (0.5 if scale > 1 else 0.06), alpha)


def _water(img: Image.Image, rnd: random.Random, top: float, a: RGB, b: RGB) -> None:
    w, h = img.size
    y0 = round(h * top)
    img.paste(_sky((w, h - y0), a, b), (0, y0))
    d = ImageDraw.Draw(img, "RGBA")
    for _ in range(170):
        y = y0 + (h - y0) * rnd.random() ** 1.6
        s = (y - y0) / (h - y0) * 0.09 + 0.012
        x = rnd.uniform(-0.1, 1) * w
        d.line(
            (x, y, x + s * w * rnd.uniform(0.5, 1.6), y),
            fill=(255, 255, 255, rnd.randint(22, 80)),
            width=max(1, h // 420),
        )


def _fir(d, x, y, s, color: RGB, snow: bool = False) -> None:
    d.rectangle((x - s * 0.05, y - s * 0.15, x + s * 0.05, y), fill=(84, 60, 44))
    for i in range(4):
        half, top = s * (0.36 - i * 0.075), y - s * (0.42 + i * 0.22)
        tri = [(x - half, top + s * 0.3), (x + half, top + s * 0.3), (x, top - s * 0.06)]
        d.polygon(tri, fill=_mix(color, (0, 0, 0), 0.12 * (3 - i) / 3))
        if snow:
            d.polygon(
                [tri[2], (x + half * 0.55, top + s * 0.14), (x - half * 0.5, top + s * 0.12)], fill=(244, 247, 252)
            )


def _tree(d, rnd, x, y, s, color: RGB) -> None:
    d.polygon(
        [(x - s * 0.05, y), (x + s * 0.05, y), (x + s * 0.02, y - s * 0.6), (x - s * 0.02, y - s * 0.6)],
        fill=(96, 70, 50),
    )
    for _ in range(9):
        r = s * rnd.uniform(0.16, 0.27)
        cx, cy = x + rnd.uniform(-0.25, 0.25) * s, y - s * rnd.uniform(0.5, 0.95)
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=_mix(color, (255, 246, 190), rnd.uniform(0, 0.2)))


def _house(d, rnd, x, y, w, h, wall: RGB, roof: RGB, flat: bool = False) -> None:
    d.rectangle((x, y - h, x + w, y), fill=wall)
    if flat:
        d.rectangle((x - w * 0.03, y - h - h * 0.05, x + w * 1.03, y - h), fill=roof)
    else:
        d.polygon(
            [(x - w * 0.08, y - h), (x + w * 1.08, y - h), (x + w * 0.84, y - h * 1.42), (x + w * 0.16, y - h * 1.42)],
            fill=roof,
        )
    cols, rows = max(2, round(w / h * 2.4)), max(1, round(h / w * 2.2))
    for i in range(cols):
        for j in range(rows):
            wx, wy = x + w * (i + 0.5) / cols, y - h * (1 - (j + 0.35) / (rows + 0.4))
            s = min(w / cols, h / rows) * 0.2
            lit = rnd.random() < 0.3
            d.rectangle((wx - s, wy - s * 1.3, wx + s, wy + s * 1.3), fill=(250, 220, 150) if lit else (92, 112, 130))


# --- décors : chacun rend la hauteur (0..1) où se tiennent les personnages ---


def _sea(img, rnd):
    w, h = img.size
    img.paste(_sky((w, h), (104, 168, 214), (224, 236, 234)))
    _clouds(img, rnd)
    _sun(img, rnd.uniform(0.15, 0.85), 0.16, 0.028)
    _water(img, rnd, 0.5, (70, 140, 172), (120, 192, 196))
    d = ImageDraw.Draw(img)
    side = rnd.choice((0, 1))
    for i in range(3):
        x = w * (side + (0.05 + i * 0.09) * (1 - 2 * side))
        r = w * (0.17 - i * 0.035)
        d.polygon(
            [
                (x - r, h * 0.55),
                (x - r * 0.5, h * (0.36 + i * 0.04)),
                (x + r * 0.3, h * (0.33 + i * 0.05)),
                (x + r, h * 0.55),
            ],
            fill=_mix((150, 112, 96), (90, 80, 84), i / 3),
        )
    bx = w * rnd.uniform(0.35, 0.65)
    d.polygon(
        [
            (bx - w * 0.03, h * 0.56),
            (bx + w * 0.03, h * 0.56),
            (bx + w * 0.022, h * 0.578),
            (bx - w * 0.022, h * 0.578),
        ],
        fill=(150, 52, 48),
    )
    d.polygon([(bx, h * 0.55), (bx, h * 0.44), (bx + w * 0.026, h * 0.545)], fill=(250, 246, 236))
    _ridge(d, rnd, w, h, 0.8, 0.018, (232, 208, 160), 1.4)
    if rnd.random() < 0.7:
        px, py, r = w * rnd.uniform(0.1, 0.25), h * 0.9, w * 0.085
        d.line((px, py, px + r * 0.2, py - r * 2), fill=(236, 230, 220), width=w // 220)
        for i in range(6):
            a = 180 + i * 30
            d.pieslice(
                (px + r * 0.2 - r, py - r * 2.6, px + r * 0.2 + r, py - r * 0.9),
                a,
                a + 30,
                fill=(214, 74, 62) if i % 2 else (248, 240, 224),
            )
    return 0.99


def _mountain(img, rnd, snow=False):
    w, h = img.size
    img.paste(_sky((w, h), (96, 150, 206), (226, 234, 238)))
    _clouds(img, rnd, 3)
    d = ImageDraw.Draw(img)
    far = _ridge(d, rnd, w, h, 0.44, 0.16, (132, 150, 176), 0.9)
    for x, y in far[:: max(1, len(far) // 60)]:
        if y < h * 0.4:
            s = (h * 0.42 - y) * 0.5
            d.polygon([(x, y), (x - s * 0.5, y + s), (x, y + s * 0.7), (x + s * 0.5, y + s)], fill=(246, 249, 253))
    _ridge(d, rnd, w, h, 0.58, 0.09, (196, 208, 224) if snow else (96, 128, 116))
    _ridge(d, rnd, w, h, 0.72, 0.05, (232, 238, 246) if snow else (112, 148, 92), 1.3)
    for _ in range(26):
        x, s = rnd.uniform(0, w), h * rnd.uniform(0.08, 0.17)
        _fir(d, x, h * rnd.uniform(0.7, 0.8), s, (52, 88, 72), snow)
    _ridge(d, rnd, w, h, 0.84, 0.02, (246, 249, 253) if snow else (136, 170, 96), 1.4)
    return 0.99


def _snow(img, rnd):
    y = _mountain(img, rnd, True)
    d = ImageDraw.Draw(img, "RGBA")
    w, h = img.size
    for _ in range(240):
        x, yy, r = rnd.uniform(0, w), rnd.uniform(0, h), rnd.uniform(0.0008, 0.0026) * w
        d.ellipse((x - r, yy - r, x + r, yy + r), fill=(255, 255, 255, 190))
    return y


def _lake(img, rnd):
    w, h = img.size
    img.paste(_sky((w, h), (246, 176, 122), (252, 226, 184)))
    _sun(img, rnd.uniform(0.3, 0.7), 0.3, 0.03, (255, 236, 176))
    d = ImageDraw.Draw(img)
    _ridge(d, rnd, w, h, 0.42, 0.09, (150, 120, 142))
    _ridge(d, rnd, w, h, 0.5, 0.04, (104, 88, 116))
    _water(img, rnd, 0.55, (220, 156, 132), (92, 92, 128))
    d = ImageDraw.Draw(img)
    x = w * rnd.uniform(0.55, 0.75)
    for i in range(7):
        t = i / 6
        y, half = h * (0.66 + 0.34 * t), w * (0.03 + 0.11 * t)
        d.polygon(
            [(x - half, y), (x + half, y), (x + half * 1.12, y + h * 0.045), (x - half * 1.12, y + h * 0.045)],
            fill=_mix((112, 84, 70), (142, 106, 84), t),
        )
    return 0.99


def _village(img, rnd):
    w, h = img.size
    img.paste(_sky((w, h), (118, 176, 216), (238, 232, 214)))
    _clouds(img, rnd)
    d = ImageDraw.Draw(img)
    _ridge(d, rnd, w, h, 0.5, 0.05, (132, 162, 124))
    cx = w * rnd.uniform(0.3, 0.7)
    d.rectangle((cx - w * 0.028, h * 0.22, cx + w * 0.028, h * 0.7), fill=(222, 208, 186))
    d.polygon([(cx - w * 0.036, h * 0.22), (cx + w * 0.036, h * 0.22), (cx, h * 0.05)], fill=(98, 92, 104))
    x = -w * 0.03
    while x < w:
        hw, hh = w * rnd.uniform(0.11, 0.18), h * rnd.uniform(0.2, 0.32)
        _house(
            d,
            rnd,
            x,
            h * 0.74,
            hw,
            hh,
            rnd.choice([(238, 220, 188), (232, 200, 166), (244, 234, 214), (222, 188, 164)]),
            rnd.choice([(178, 92, 70), (158, 84, 70), (120, 96, 92)]),
        )
        x += hw * 1.12
    d.rectangle((0, h * 0.74, w, h), fill=(206, 190, 164))
    for i in range(24):  # guirlande de la fête
        t = i / 23
        gx, gy = w * t, h * (0.3 + 0.1 * math.sin(math.pi * ((t * 3) % 1)))
        d.polygon(
            [(gx, gy), (gx + w * 0.022, gy), (gx + w * 0.011, gy + h * 0.04)],
            fill=[(52, 92, 160), (246, 244, 238), (204, 62, 58)][i % 3],
        )
    return 0.99


def _garden(img, rnd):
    w, h = img.size
    img.paste(_sky((w, h), (142, 194, 222), (236, 240, 220)))
    d = ImageDraw.Draw(img)
    for i in range(9):
        _tree(
            d,
            rnd,
            w * (i + rnd.random()) / 9,
            h * 0.66,
            h * rnd.uniform(0.4, 0.6),
            rnd.choice([(92, 140, 78), (116, 158, 84), (80, 126, 84)]),
        )
    d.rectangle((0, h * 0.62, w, h), fill=(140, 180, 96))
    _ridge(d, rnd, w, h, 0.7, 0.012, (156, 194, 104), 1.4)
    for _ in range(150):
        x, y = rnd.uniform(0, w), h * rnd.uniform(0.72, 0.99)
        r = w * 0.0035 * (0.4 + (y / h - 0.7) * 3)
        d.ellipse(
            (x - r, y - r, x + r, y + r),
            fill=rnd.choice([(250, 246, 238), (238, 190, 74), (222, 96, 104), (196, 132, 196)]),
        )
    return 0.99


def _room(img, rnd, wall: RGB, floor: RGB):
    w, h = img.size
    img.paste(_sky((w, h), _mix(wall, (0, 0, 0), 0.1), wall))
    d = ImageDraw.Draw(img)
    for x in range(0, w, w // 22):
        d.line((x, 0, x, h * 0.78), fill=_mix(wall, (255, 255, 255), 0.12), width=w // 260)
    d.rectangle((0, h * 0.78, w, h), fill=floor)
    d.rectangle((0, h * 0.765, w, h * 0.785), fill=_mix(wall, (255, 255, 255), 0.5))
    return d


def _christmas(img, rnd):
    w, h = img.size
    d = _room(img, rnd, (176, 104, 88), (122, 84, 62))
    x = w * rnd.choice((0.16, 0.84))
    _fir(d, x, h * 0.93, h * 0.82, (46, 98, 70))
    for _ in range(46):
        t = rnd.random()
        px, py = x + rnd.uniform(-1, 1) * h * 0.25 * t, h * (0.16 + 0.62 * t)
        r = h * rnd.uniform(0.007, 0.014)
        d.ellipse(
            (px - r, py - r, px + r, py + r),
            fill=rnd.choice([(250, 214, 110), (214, 62, 60), (240, 240, 246), (92, 142, 202)]),
        )
    s = h * 0.03
    d.regular_polygon((x, h * 0.07, s), 3, fill=(252, 220, 120))
    d.regular_polygon((x, h * 0.07, s), 3, rotation=180, fill=(252, 220, 120))
    for i in range(4):
        gx, g = x + (i - 1.8) * h * 0.13, h * rnd.uniform(0.07, 0.11)
        c = rnd.choice([(196, 60, 60), (62, 104, 160), (232, 190, 92), (88, 142, 104)])
        d.rectangle((gx, h * 0.96 - g, gx + g * 1.2, h * 0.96), fill=c)
        d.rectangle((gx + g * 0.5, h * 0.96 - g, gx + g * 0.68, h * 0.96), fill=(250, 244, 228))
    return 0.99


def _party(img, rnd):
    w, h = img.size
    d = _room(img, rnd, (214, 190, 152), (150, 112, 82))
    for i in range(7):
        x, y, r = w * rnd.uniform(0.04, 0.96), h * rnd.uniform(0.08, 0.26), h * 0.05
        d.line((x, y + r, x + r * 0.4, y + r * 4), fill=(120, 110, 104), width=w // 700 or 1)
        d.ellipse(
            (x - r * 0.85, y - r, x + r * 0.85, y + r),
            fill=[(210, 78, 72), (74, 128, 176), (236, 190, 80), (110, 164, 110)][i % 4],
        )
    return 0.93


def _cake(img, rnd):
    """Au premier plan, devant les personnages."""
    w, h = img.size
    d = ImageDraw.Draw(img)
    d.rectangle((0, h * 0.86, w, h), fill=(244, 238, 226))
    x, r = w * 0.5, w * 0.11
    d.rectangle((x - r, h * 0.76, x + r, h * 0.92), fill=(250, 226, 214))
    d.rectangle((x - r, h * 0.76, x + r, h * 0.795), fill=(196, 92, 98))
    for i in range(7):
        cx = x + (i - 3) * r * 0.28
        d.rectangle((cx - w * 0.002, h * 0.71, cx + w * 0.002, h * 0.765), fill=(92, 142, 190))
        d.ellipse((cx - w * 0.004, h * 0.685, cx + w * 0.004, h * 0.715), fill=(255, 206, 96))


def _desert(img, rnd):
    w, h = img.size
    img.paste(_sky((w, h), (112, 172, 208), (250, 226, 190)))
    _sun(img, rnd.uniform(0.2, 0.8), 0.2, 0.026)
    d = ImageDraw.Draw(img)
    _ridge(d, rnd, w, h, 0.5, 0.05, (222, 158, 110))
    x = -w * 0.02
    while x < w:
        hw, hh = w * rnd.uniform(0.1, 0.17), h * rnd.uniform(0.14, 0.36)
        _house(
            d,
            rnd,
            x,
            h * 0.72,
            hw,
            hh,
            rnd.choice([(206, 126, 88), (218, 144, 102), (194, 112, 82)]),
            (180, 100, 74),
            True,
        )
        x += hw * rnd.uniform(0.95, 1.2)
    _ridge(d, rnd, w, h, 0.74, 0.012, (232, 184, 132), 1.4)
    for _ in range(3):
        x, s = w * rnd.uniform(0.05, 0.95), h * rnd.uniform(0.34, 0.5)
        d.line((x, h * 0.8, x + s * 0.06, h * 0.8 - s), fill=(120, 86, 62), width=w // 110)
        for k in range(9):
            a = math.radians(180 + k * 22.5)
            d.line(
                (
                    x + s * 0.06,
                    h * 0.8 - s,
                    x + s * 0.06 + math.cos(a) * s * 0.34,
                    h * 0.8 - s + math.sin(a) * s * 0.2 + s * 0.06,
                ),
                fill=(82, 122, 74),
                width=w // 150,
            )
    return 0.99


def _canal(img, rnd):
    w, h = img.size
    img.paste(_sky((w, h), (150, 190, 216), (244, 226, 200)))
    d = ImageDraw.Draw(img)
    for side in (0, 1):
        for i in range(4):
            t = i / 4
            hw, top = w * (0.17 - 0.03 * i), h * (0.06 + 0.1 * i)
            x = w * 0.13 * i if side == 0 else w - w * 0.13 * i - hw
            _house(
                d,
                rnd,
                x,
                h * 0.64,
                hw,
                h * 0.64 - top - h * 0.1,
                _mix(rnd.choice([(224, 150, 112), (236, 200, 148), (206, 124, 110)]), (232, 220, 206), t * 0.5),
                (150, 88, 72),
            )
    _water(img, rnd, 0.62, (120, 164, 160), (64, 112, 122))
    d = ImageDraw.Draw(img)
    x, y, s = w * rnd.uniform(0.35, 0.6), h * 0.74, w * 0.16
    d.polygon(
        [
            (x - s, y - h * 0.05),
            (x - s * 0.7, y),
            (x + s * 0.7, y),
            (x + s, y - h * 0.06),
            (x + s * 0.72, y + h * 0.035),
            (x - s * 0.72, y + h * 0.035),
        ],
        fill=(40, 36, 40),
    )
    return 0.99


def _camp(img, rnd):
    y = _mountain(img, rnd)
    w, h = img.size
    d = ImageDraw.Draw(img)
    x, s = w * rnd.choice((0.2, 0.78)), w * 0.13
    d.polygon([(x - s, h * 0.92), (x, h * 0.62), (x + s, h * 0.92)], fill=(226, 134, 62))
    d.polygon([(x - s * 0.3, h * 0.92), (x, h * 0.62), (x + s * 0.3, h * 0.92)], fill=(150, 80, 44))
    return y


SCENES = {
    "sea": _sea, "mountain": _mountain, "snow": _snow, "lake": _lake, "village": _village, "garden": _garden,
    "christmas": _christmas, "party": _party, "desert": _desert, "canal": _canal, "camp": _camp,
}  # fmt: skip


def _figure(d: ImageDraw.ImageDraw, p: Person, x: float, feet: float, size: float, rnd: random.Random) -> tuple:
    """Un personnage en buste, tête de diamètre `size` ; rend le cadre de son visage en pixels."""
    r = size / 2
    cy = feet - size * 1.55
    dark = _mix(p.hair, (0, 0, 0), 0.15)
    if p.style == "long":
        d.rounded_rectangle((x - r * 1.16, cy - r * 0.9, x + r * 1.16, cy + r * 1.5), r * 0.8, fill=dark)
    if p.style == "bun":
        d.ellipse((x - r * 0.45, cy - r * 1.62, x + r * 0.45, cy - r * 0.75), fill=dark)
    d.rounded_rectangle((x - r * 1.75, cy + r * 1.15, x + r * 1.75, feet + size * 1.6), r * 0.8, fill=p.top)
    d.polygon(
        [(x - r * 0.55, cy + r * 1.15), (x + r * 0.55, cy + r * 1.15), (x, cy + r * 1.75)],
        fill=_mix(p.skin, (0, 0, 0), 0.08),
    )
    d.rectangle((x - r * 0.34, cy + r * 0.6, x + r * 0.34, cy + r * 1.25), fill=_mix(p.skin, (0, 0, 0), 0.1))
    for s in (-1, 1):
        d.ellipse((x + s * r * 0.95 - r * 0.17, cy - r * 0.12, x + s * r * 0.95 + r * 0.17, cy + r * 0.3), fill=p.skin)
    d.ellipse((x - r * 0.94, cy - r * 1.08, x + r * 0.94, cy + r * 1.08), fill=p.skin)
    if p.beard:
        d.chord((x - r * 0.9, cy - r * 0.62, x + r * 0.9, cy + r * 1.14), 18, 162, fill=dark)
    if p.style == "curly":
        for k in range(11):
            a = math.radians(180 + k * 18)
            cx, yy = x + math.cos(a) * r * 0.86, cy - r * 0.2 + math.sin(a) * r * 0.86
            d.ellipse((cx - r * 0.34, yy - r * 0.34, cx + r * 0.34, yy + r * 0.34), fill=p.hair)
    elif p.style != "bald":
        d.chord((x - r * 1.02, cy - r * 1.18, x + r * 1.02, cy + r * 0.62), 186, 354, fill=p.hair)
    else:
        for s in (-1, 1):
            d.ellipse(
                (x + s * r * 0.86 - r * 0.2, cy - r * 0.5, x + s * r * 0.86 + r * 0.2, cy + r * 0.05), fill=p.hair
            )
    look = rnd.uniform(-0.05, 0.05) * r
    for s in (-1, 1):
        ex = x + s * r * 0.38 + look
        d.ellipse((ex - r * 0.09, cy - r * 0.06, ex + r * 0.09, cy + r * 0.14), fill=(44, 34, 34))
        d.ellipse(
            (x + s * r * 0.55 - r * 0.17, cy + r * 0.26, x + s * r * 0.55 + r * 0.17, cy + r * 0.48),
            fill=_mix(p.skin, (226, 104, 96), 0.28),
        )
        if p.glasses:
            d.ellipse(
                (ex - r * 0.26, cy - r * 0.2, ex + r * 0.26, cy + r * 0.3),
                outline=(52, 46, 48),
                width=max(2, round(r * 0.05)),
            )
    d.arc(
        (x - r * 0.3 + look, cy + r * 0.24, x + r * 0.3 + look, cy + r * 0.68),
        20,
        160,
        fill=(150, 62, 58),
        width=max(2, round(r * 0.07)),
    )
    return x - r * 0.95, cy - r * 1.05, r * 1.9, r * 2.1


def _age(img: Image.Image, look: str, rnd: random.Random) -> Image.Image:
    """Teinte de l'époque, grain et vignettage."""
    if look == "bw":
        img = ImageOps.colorize(
            ImageEnhance.Contrast(ImageOps.grayscale(img)).enhance(1.12), (30, 26, 24), (246, 240, 228)
        )
    elif look == "faded":
        img = Image.blend(ImageEnhance.Color(img).enhance(0.66), Image.new("RGB", img.size, (236, 178, 128)), 0.2)
    elif look == "warm":
        img = Image.blend(ImageEnhance.Color(img).enhance(0.9), Image.new("RGB", img.size, (244, 200, 140)), 0.1)
    grain = {"bw": 11, "faded": 9, "warm": 6}.get(look, 3)
    noise = np.random.default_rng(rnd.randrange(1 << 30)).normal(0, grain, (img.height, img.width, 1))
    y, x = np.mgrid[-1 : 1 : img.height * 1j, -1 : 1 : img.width * 1j]
    shade = 1 - (0.06 if look == "modern" else 0.2) * np.clip(x * x + y * y - 0.35, 0, None)[..., None]
    return Image.fromarray(np.clip(np.asarray(img, np.float32) * shade + noise, 0, 255).astype(np.uint8), "RGB")


def photo(shot: Shot) -> tuple[Image.Image, list[tuple[str, Box]]]:
    """La photo et ses visages : (nom, cadre normalisé), de gauche à droite."""
    rnd = random.Random(shot.seed)
    w, h = shot.size
    big = Image.new("RGB", (w * 3 // 2, h * 3 // 2))  # dessinée plus grand : la réduction lisse les contours
    bw, bh = big.size
    feet = SCENES[shot.scene](big, rnd) * bh
    d = ImageDraw.Draw(big)
    n, faces = len(shot.who), []
    size = min(bh * 0.27, bw * 0.62 / max(n, 1) / 1.8)
    for i, name in enumerate(shot.who):
        x = bw * (0.5 + (i - (n - 1) / 2) * min(0.24, 0.72 / n)) + rnd.uniform(-0.015, 0.015) * bw
        s = size * rnd.uniform(0.92, 1.06)
        fx, fy, fw, fh = _figure(d, PEOPLE.get(name, NO_ONE), x, feet - rnd.uniform(0, 0.05) * bh, s, rnd)
        faces.append((name, (fx / bw, fy / bh, fw / bw, fh / bh)))
    if shot.scene == "party":
        _cake(big, rnd)
    return _age(big.resize((w, h), Image.Resampling.LANCZOS), shot.look, rnd), faces


def scan(shot: Shot, tilt: float) -> tuple[Image.Image, list[tuple[str, Box]]]:
    """Le tirage de cette photo, posé de travers sur une table et photographié au téléphone."""
    img, faces = photo(shot)
    w, h = img.size
    border = round(w * 0.03)
    pic = ImageOps.expand(img, border, (246, 241, 230))
    W, H = round(w * 1.3), round(h * 1.38)
    rng = np.random.default_rng(shot.seed)
    grain = np.repeat(rng.normal(0, 1, (H, 1)), W, 1) + np.repeat(rng.normal(0, 1, (H // 6 + 1, 1)), 6, 0)[:H] * 1.8
    table = Image.fromarray(np.clip(np.array([58, 42, 34]) + grain[..., None] * 3.2, 0, 255).astype(np.uint8), "RGB")
    turned = pic.convert("RGBA").rotate(tilt, Image.Resampling.BICUBIC, expand=True)
    at = ((W - turned.width) // 2, (H - turned.height) // 2)
    mask = Image.new("L", (W, H), 0)
    mask.paste(turned.getchannel("A"), at)
    shadow = ImageChops.offset(mask, 10, 14).filter(ImageFilter.GaussianBlur(14)).point(lambda v: v * 150 // 255)
    table.paste((14, 10, 8), (0, 0), shadow)
    table.paste(turned.convert("RGB"), at, turned.getchannel("A"))
    a, out = math.radians(-tilt), []
    for name, (x, y, fw, fh) in faces:
        cx, cy = (x + fw / 2 - 0.5) * w, (y + fh / 2 - 0.5) * h
        px, py = W / 2 + cx * math.cos(a) - cy * math.sin(a), H / 2 + cx * math.sin(a) + cy * math.cos(a)
        out.append((name, (px / W - fw * w / W / 2, py / H - fh * h / H / 2, fw * w / W, fh * h / H)))
    return table, out
