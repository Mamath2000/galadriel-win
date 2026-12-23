"""Configuration lue depuis les variables d'environnement.

Les chemins d'une instance ne sont pas ici : ils dérivent de `GALADRIEL_DATA` et de l'identifiant de l'instance
(`instance.InstancePaths`). Arborescence (docs/architecture.md) :

    GALADRIEL_DATA/
      console/core.db              base commune : registre des instances, comptes, sessions
      shared/geonames/             lieux GeoNames (fichiers téléchargés et geonames.db), communs, en lecture seule
      instances/<id>/              une instance : library, inbox, atelier, archive, state
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .db import sqlite_url


def _tri(value: str | None) -> bool | None:
    """`true` / `false` forcent, vide ou absent = laisser décider."""
    if value is None or value.strip() == "":
        return None
    return value.strip().lower() == "true"


@dataclass(frozen=True)
class Settings:
    # Racine des données : base commune, données partagées et instances.
    data: Path
    # Sessions : fin après ce délai sans utilisation, et dans tous les cas ce nombre de jours après la connexion.
    session_idle_hours: float = 12
    session_max_days: float = 7
    # Attribut Secure du cookie : True / False forcent ; None = selon la requête (https, ou proxy de confiance).
    cookie_secure: bool | None = None
    # Adresse EXACTE du proxy inverse devant l'API : seul lui peut dicter l'adresse (X-Forwarded-For) et le schéma.
    trust_proxy: str = ""
    # Corbeille de la bibliothèque : une suppression reste restaurable ce nombre de jours (homelab#423).
    trash_days: float = 30
    # Scans de bibliothèque menés en même temps, toutes instances confondues (homelab#459) ; les autres attendent.
    max_scans: int = 1
    # Rôle du processus (homelab#509) : `viewer`, le serveur, consulte et partage la bibliothèque reçue de GalWin, sans
    # aucune route qui modifie ses fichiers ni l'atelier ; `editor`, le moteur local de GalWin, a tout. Posé par le
    # lanceur de GalWin seulement : sans réglage, c'est `viewer`.
    role: Literal["viewer", "editor"] = "viewer"

    @property
    def editor(self) -> bool:
        return self.role == "editor"

    @property
    def core_db(self) -> Path:
        return self.data / "console" / "core.db"

    @property
    def core_url(self) -> str:
        return sqlite_url(self.core_db)

    @property
    def geonames(self) -> Path:
        """Fichiers GeoNames téléchargés (cache) et leur base."""
        return self.data / "shared" / "geonames"

    @property
    def geo_url(self) -> str:
        return sqlite_url(self.geonames / "geonames.db")

    @property
    def instances(self) -> Path:
        return self.data / "instances"

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            data=Path(os.environ.get("GALADRIEL_DATA", "./data")).resolve(),
            session_idle_hours=float(os.environ.get("GALADRIEL_SESSION_IDLE_HOURS", "12")),
            session_max_days=float(os.environ.get("GALADRIEL_SESSION_DAYS", "7")),
            cookie_secure=_tri(os.environ.get("GALADRIEL_COOKIE_SECURE")),
            trust_proxy=os.environ.get("GALADRIEL_TRUST_PROXY", "").strip(),
            trash_days=float(os.environ.get("GALADRIEL_TRASH_DAYS", "30")),
            max_scans=max(1, int(os.environ.get("GALADRIEL_MAX_SCANS", "1"))),
            role="editor" if os.environ.get("GALADRIEL_ROLE", "").strip().lower() == "editor" else "viewer",
        )
