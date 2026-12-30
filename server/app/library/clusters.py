"""Regroupement des photos par zone pour la carte du monde (homelab#405).

La carte est découpée en cases carrées de la taille d'une vignette, au zoom demandé (projection des tuiles) : plus on
zoome, plus une case est petite sur le terrain, plus la position d'une zone est précise.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

SPACING = 72  # pixels entre deux zones : une vignette et sa marge
MARGIN = 2  # cases lues autour de la vue : une zone au bord garde ses voisines, donc son nombre
MAX_LAT = 85.0511  # limite de la projection


@dataclass(frozen=True)
class Box:
    """`west` > `east` : la zone passe par le méridien 180."""

    south: float
    west: float
    north: float
    east: float

    @classmethod
    def parse(cls, text: str) -> Box:
        """« sud,ouest,nord,est » ; ValueError sinon."""
        south, west, north, east = (float(v) for v in text.split(","))
        if not (-90 <= south <= north <= 90 and -180 <= west <= 180 and -180 <= east <= 180):
            raise ValueError(text)
        return cls(south, west, north, east)


def _project(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    """Pixels depuis le coin nord-ouest du monde."""
    size = 256 * 2**zoom
    s = math.sin(math.radians(max(-MAX_LAT, min(MAX_LAT, lat))))
    return (lon + 180) / 360 * size, (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * size


def _unproject(x: float, y: float, zoom: int) -> tuple[float, float]:
    size = 256 * 2**zoom
    return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / size)))), x / size * 360 - 180


def around(box: Box, zoom: int) -> Box:
    """La zone à lire pour afficher `box` : des cases entières, plus une marge."""
    left, top = _project(box.north, box.west, zoom)
    right, bottom = _project(box.south, box.east, zoom)

    def cell(v: float, d: int) -> int:
        return (math.floor(v / SPACING) + d) * SPACING

    north, west = _unproject(cell(left, -MARGIN), cell(top, -MARGIN), zoom)
    south, east = _unproject(cell(right, MARGIN + 1), cell(bottom, MARGIN + 1), zoom)
    # au-delà de la projection (pôles), tout est ramené au bord de la carte
    north, south = (90 if north >= MAX_LAT else north), (-90 if south <= -MAX_LAT else south)
    width = east - west + (360 if box.west > box.east else 0)
    if width >= 360:
        return Box(south, -180, north, 180)
    return Box(south, west + 360 if west < -180 else west, north, east - 360 if east > 180 else east)


def cluster(points: Iterable[tuple[float, float, int, str]], zoom: int) -> list[dict]:
    """Zones de `points` (latitude, longitude, nombre de photos, une photo), de la plus remplie à la moins remplie.

    Une zone est posée au centre de sa case la plus remplie et absorbe les cases voisines que sa vignette couvrirait :
    deux vignettes ne se chevauchent jamais."""
    cells: dict[tuple[int, int], dict] = {}
    for lat, lon, n, uid in points:
        x, y = _project(lat, lon, zoom)
        new = {"count": n, "uid": uid, "x": x * n, "y": y * n, "south": lat, "north": lat, "west": lon, "east": lon}
        key = (math.floor(x / SPACING), math.floor(y / SPACING))
        c = cells.setdefault(key, new)
        if c is not new:
            c["x"] += new["x"]
            c["y"] += new["y"]
            _absorb(c, new)
    placed: dict[tuple[int, int], list[dict]] = {}
    out = []
    for _, c in sorted(cells.items(), key=lambda kv: (-kv[1]["count"], kv[0])):
        c["x"], c["y"] = c["x"] / c["count"], c["y"] / c["count"]
        i, j = math.floor(c["x"] / SPACING), math.floor(c["y"] / SPACING)
        near = [
            o
            for di in (-1, 0, 1)
            for dj in (-1, 0, 1)
            for o in placed.get((i + di, j + dj), ())
            if abs(o["x"] - c["x"]) < SPACING and abs(o["y"] - c["y"]) < SPACING
        ]
        if near:
            _absorb(min(near, key=lambda o: (o["x"] - c["x"]) ** 2 + (o["y"] - c["y"]) ** 2), c)
        else:
            placed.setdefault((i, j), []).append(c)
            out.append(c)
    for c in out:
        c["lat"], c["lon"] = _unproject(c.pop("x"), c.pop("y"), zoom)
    return sorted(out, key=lambda c: -c["count"])


def _absorb(into: dict, c: dict) -> None:
    into["count"] += c["count"]
    into["south"], into["north"] = min(into["south"], c["south"]), max(into["north"], c["north"])
    into["west"], into["east"] = min(into["west"], c["west"]), max(into["east"], c["east"])
