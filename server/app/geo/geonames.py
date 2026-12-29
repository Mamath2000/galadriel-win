"""Import des fichiers de GeoNames (https://download.geonames.org/export/dump/) dans la base GeoNames commune.

- `<PAYS>.zip` (ex. `FR.zip`) : tous les lieux du pays ; seuls les lieux habités (classe P : villes, villages,
  hameaux, lieux-dits habités) sont gardés ;
- `cities500.zip` : lieux de plus de 500 habitants (ou chefs-lieux) du monde entier, pour les voyages ;
- `admin1CodesASCII.txt`, `admin2Codes.txt`, `countryInfo.txt` : noms des régions, départements et pays, pour
  distinguer les homonymes (« Neuville-de-Poitou — Vienne, Nouvelle-Aquitaine »).

Les fichiers sont gardés dans un cache (`GALADRIEL_CONSOLE_DATA/geonames/`, à côté de `geonames.db`) et retéléchargés
seulement sur demande. L'import remplace tout le contenu des tables `geoplace` et `geoname`, dans une seule transaction.
Les instances ne font que lire cette base.
"""

from __future__ import annotations

import io
import json
import logging
import re
import urllib.request
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, insert

from ..db import Database
from ..db.geo import GeoName, GeoPlace
from .names import normalize

log = logging.getLogger("galadriel.geo")

BASE_URL = "https://download.geonames.org/export/dump/"
USER_AGENT = "galadriel (import GeoNames)"
BATCH = 5000
LAST = "import.json"
# Variantes de nom (« Londres » pour London) : seulement pour les grandes villes, pour garder une table raisonnable.
ALT_MIN_POPULATION = 100_000
ALT_MAX = 40
_ADMIN2_PREFIX = re.compile(
    r"^(Département|Departement|Province|Provincia|County|Landkreis|Kreis)\s+(de la |de l'|du |des |de |d')?", re.I
)


@dataclass
class ImportStats:
    places: int = 0
    names: int = 0
    files: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {"places": self.places, "names": self.names, "files": list(self.files)}


def fetch(cache: Path, name: str, refresh: bool = False) -> Path:
    """Fichier GeoNames du cache, téléchargé s'il manque (ou avec `refresh`) ; écriture atomique."""
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / name
    if path.is_file() and not refresh:
        return path
    log.info("téléchargement de %s", name)
    req = urllib.request.Request(BASE_URL + name, headers={"User-Agent": USER_AGENT})
    tmp = path.with_name(f".{name}.part")
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:  # noqa: S310 - URL fixe en https
        while chunk := r.read(1 << 20):
            f.write(chunk)
        expected = r.headers.get("Content-Length")
        if expected and f.tell() != int(expected):  # connexion coupée : un fichier tronqué ne va pas dans le cache
            raise OSError(f"{name} : téléchargement interrompu ({f.tell()} octets sur {expected})")
    tmp.replace(path)
    return path


def _lines(path: Path, member: str | None = None) -> Iterator[list[str]]:
    """Lignes (champs séparés par des tabulations) d'un fichier texte ou d'un membre d'archive zip ; commentaires
    `#` ignorés."""
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as z:
            name = member or path.stem + ".txt"
            with z.open(name) as raw:
                yield from _parse(io.TextIOWrapper(raw, encoding="utf-8"))
    else:
        with open(path, encoding="utf-8") as f:
            yield from _parse(f)


def _parse(f) -> Iterator[list[str]]:
    for line in f:
        if line.startswith("#") or not line.strip():
            continue
        yield line.rstrip("\n").split("\t")


def _admin2_name(name: str) -> str:
    """`Département de la Vienne` → `Vienne`."""
    return _ADMIN2_PREFIX.sub("", name).strip() or name


def load(
    db: Database, cache: Path, countries: list[str], cities: str | None = "cities500", refresh: bool = False
) -> ImportStats:
    """Télécharge (au besoin) puis importe les lieux des `countries` (classe P) et de `cities`."""
    admin1 = {f[0]: f[1] for f in _lines(fetch(cache, "admin1CodesASCII.txt", refresh)) if len(f) > 1}
    admin2 = {f[0]: _admin2_name(f[1]) for f in _lines(fetch(cache, "admin2Codes.txt", refresh)) if len(f) > 1}
    country_names = {f[0]: f[4] for f in _lines(fetch(cache, "countryInfo.txt", refresh)) if len(f) > 4}

    sources: list[tuple[Path, bool]] = [(fetch(cache, f"{c.upper()}.zip", refresh), True) for c in countries]
    if cities:
        sources.append((fetch(cache, f"{cities}.zip", refresh), False))

    places: dict[int, dict] = {}
    keys: dict[int, set[str]] = {}
    for path, only_populated in sources:
        for f in _lines(path):
            if len(f) < 15 or (only_populated and f[6] != "P"):
                continue
            gid = int(f[0])
            if gid in places:
                continue
            try:
                lat, lon = float(f[4]), float(f[5])
                population = int(f[14] or 0)
            except ValueError:
                continue
            cc = f[8]
            places[gid] = {
                "id": gid,
                "name": f[1][:200],
                "admin1": admin1.get(f"{cc}.{f[10]}"),
                "admin2": admin2.get(f"{cc}.{f[10]}.{f[11]}"),
                "country": cc[:2],
                "country_name": country_names.get(cc),
                "lat": lat,
                "lon": lon,
                "population": population,
                "feature": f[7][:10],
            }
            names = {normalize(f[1]), normalize(f[2])}
            if population >= ALT_MIN_POPULATION and f[3]:
                alts = [normalize(a) for a in f[3].split(",")]
                names.update([a for a in alts if a and len(a) <= 100][:ALT_MAX])
            keys[gid] = {k[:200] for k in names if k}

    stats = ImportStats(
        places=len(places), names=sum(len(k) for k in keys.values()), files=tuple(p.name for p, _ in sources)
    )
    with db.session() as s:
        s.execute(delete(GeoName))
        s.execute(delete(GeoPlace))
        rows = list(places.values())
        for i in range(0, len(rows), BATCH):
            s.execute(insert(GeoPlace), rows[i : i + BATCH])
        pairs = [{"key": k, "place_id": gid} for gid, ks in keys.items() for k in ks]
        for i in range(0, len(pairs), BATCH):
            s.execute(insert(GeoName), pairs[i : i + BATCH])
    # Paramètres du dernier import : `db-rebuild` réimporte la même chose depuis le cache.
    (cache / LAST).write_text(json.dumps({"countries": countries, "cities": cities}), encoding="utf-8")
    log.info("lieux importés : %s", stats.as_dict())
    return stats


def reload_last(db: Database, cache: Path) -> ImportStats | None:
    """Refait le dernier import depuis le cache (base GeoNames recréée) ; None s'il n'y en a pas eu."""
    try:
        last = json.loads((cache / LAST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return load(db, cache, last.get("countries") or [], last.get("cities"))
