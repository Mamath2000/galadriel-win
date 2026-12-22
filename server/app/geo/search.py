"""Recherche d'un lieu GeoNames par le début de son nom (ou d'une de ses variantes)."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import case, func, select

from ..db import Database
from ..db.geo import GeoName, GeoPlace
from .names import normalize, prefix_bounds

BIG_CITY = 100_000


@dataclass(frozen=True)
class Place:
    id: int
    name: str
    label: str  # « Neuville-de-Poitou — Vienne, Nouvelle-Aquitaine »
    lat: float
    lon: float
    country: str

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "label": self.label,
            "lat": self.lat,
            "lon": self.lon,
            "country": self.country,
        }


def label(p: GeoPlace, home: str = "FR") -> str:
    """Nom suivi de ce qui le distingue : le département dans le pays `home` (les noms de région de GeoNames sont en
    anglais), sinon la région et le pays."""
    if p.country == home:
        where = [p.admin2 or p.admin1]
    else:
        where = [p.admin1, p.country_name or p.country]
    where = [x for x in dict.fromkeys(where) if x and x != p.name]
    return f"{p.name} — {', '.join(where)}" if where else p.name


def available(db: Database) -> bool:
    with db.session() as s:
        return s.scalar(select(func.count()).select_from(GeoPlace).limit(1)) > 0


def search(db: Database, q: str, limit: int = 10, home: str = "FR") -> list[Place]:
    """Lieux dont un nom commence par `q` (sans accents ni casse) : nom exact d'abord, puis les grandes villes, le pays
    `home`, le reste ; à égalité, les plus peuplés."""
    key = normalize(q)
    if not key:
        return []
    lo, hi = prefix_bounds(key)
    order = (
        case((GeoName.key == key, 0), else_=1),
        # Grandes villes (Rome, Londres) puis le pays `home`, puis le reste.
        case((GeoPlace.population >= BIG_CITY, 0), (GeoPlace.country == home, 1), else_=2),
        GeoPlace.population.desc(),
        GeoPlace.name,
    )
    q = (
        select(GeoPlace)
        .join(GeoName, GeoName.place_id == GeoPlace.id)
        .where(GeoName.key >= lo, GeoName.key < hi)
        .order_by(*order)
        .limit(limit * 4)  # un lieu peut répondre par plusieurs de ses noms
    )
    with db.session() as s:
        rows = list(dict.fromkeys(s.scalars(q)))[:limit]
        return [Place(p.id, p.name, label(p, home), p.lat, p.lon, p.country) for p in rows]
