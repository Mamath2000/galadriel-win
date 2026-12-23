"""Lieux récents : ceux choisis avec des coordonnées (groupe ou photo de l'atelier), proposés en premier ensuite.

Un fichier JSON (`state/places.json` de l'instance), le plus récent d'abord, sans doublon (même nom, mêmes coordonnées).
Fichier illisible : ignoré (liste vide), et remplacé au prochain choix.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from ..atelier.files import write_json_atomic
from ..atelier.groups import Geo
from .names import normalize

MAX = 200


class RecentPlaces:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def _read(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        out = []
        for item in data if isinstance(data, list) else []:
            try:
                out.append({"place": str(item["place"]), "geo": Geo.model_validate(item["geo"])})
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def list(self, q: str = "", limit: int = 10) -> list[tuple[str, Geo]]:
        """Lieux récents dont un mot commence par `q` (tous si `q` est vide), le plus récent d'abord."""
        key = normalize(q)
        items = [(i["place"], i["geo"]) for i in self._read()]
        if key:
            items = [(p, g) for p, g in items if f" {normalize(p)}".find(f" {key}") >= 0]
        return items[:limit]

    def add(self, place: str | None, geo: Geo | None) -> None:
        """Note un lieu choisi avec ses coordonnées (en tête de liste)."""
        if not place or not geo:
            return
        with self._lock:
            items = [i for i in self._read() if not (i["place"] == place and _same(i["geo"], geo))]
            items.insert(0, {"place": place, "geo": geo})
            write_json_atomic(
                self.path, [{"place": i["place"], "geo": i["geo"].model_dump(mode="json")} for i in items[:MAX]]
            )


def _same(a: Geo, b: Geo) -> bool:
    return round(a.lat, 4) == round(b.lat, 4) and round(a.lon, 4) == round(b.lon, 4)
