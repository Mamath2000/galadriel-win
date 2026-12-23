"""Réglages du serveur modifiables dans la console, écran « Réglages », gardés dans la base commune (`server_settings`).

La console les écrit ; Galadriel y relit le plafond de scans, sans redémarrage. Rien de secret n'a sa place ici :
Galadriel, exposé, lit cette base (le compte SMTP et la clé de Syncthing sont dans
`console/secret_file.py`).
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from .auth.sessions import utcnow
from .db import Database
from .db.core import ServerSettings

MAX_SCANS = 8


@dataclass(frozen=True)
class Values:
    public_url: str = ""  # vide : `GALADRIEL_PUBLIC_URL` de la console, si elle est donnée
    max_scans: int = 1  # scans de bibliothèque menés en même temps, toutes instances confondues


def valid_url(url: str) -> bool:
    """Une adresse à laquelle ajouter `/#/…` : http(s), sans requête ni fragment."""
    try:
        parts = urlsplit(url)
        return parts.scheme in ("http", "https") and bool(parts.hostname) and not (parts.query or parts.fragment)
    except ValueError:
        return False


def read(core: Database) -> Values:
    with core.session() as s:
        row = s.get(ServerSettings, 1)
        return Values(row.public_url, row.max_scans) if row else Values()


def write(core: Database, values: Values) -> None:
    with core.session() as s:
        s.merge(ServerSettings(id=1, public_url=values.public_url, max_scans=values.max_scans, updated_at=utcnow()))
