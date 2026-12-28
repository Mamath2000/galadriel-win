"""Configuration lue depuis les variables d'environnement.

Les chemins d'une instance ne sont pas ici : ils dérivent des trois racines (`Roots`) et de l'identifiant de l'instance
(`instance.InstancePaths`). Quatre emplacements, chacun sur le disque voulu (docs/configuration.md#répertoires), et le
dossier des secrets de la console, que Galadriel ne voit pas :

    GALADRIEL_CONSOLE_DATA/        core.db (registre, comptes, sessions, réglages) et geonames/ (lieux, communs)
    GALADRIEL_INSTANCES/<id>/      une instance : library, state
    GALADRIEL_INBOX/<id>/          sa boîte d'arrivée, et l'atelier dans .atelier/
    GALADRIEL_ARCHIVES/<id>/       ses originaux, RAW et JSON après export
    GALADRIEL_CONSOLE_SECRETS/     console.json : compte SMTP et clé de Syncthing (console seulement)

`GALADRIEL_DATA` les remplace par une racine unique : c'est la disposition du moteur local de GalWin, où l'archive reste
dans l'instance (`instances/<id>/archive/`). Le serveur ne s'en sert pas.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .db import sqlite_url


def _tri(value: str | None) -> bool | None:
    """`true` / `false` forcent, vide ou absent = laisser décider."""
    if value is None or value.strip() == "":
        return None
    return value.strip().lower() == "true"


@dataclass(frozen=True)
class Roots:
    """Les racines des dossiers d'instances, chacune avec un sous-dossier par instance."""

    instances: Path
    inbox: Path
    archives: Path | None = None  # None : l'archive reste dans l'instance (racine unique)

    def all(self) -> list[Path]:
        return [r for r in (self.instances, self.inbox, self.archives) if r is not None]


@dataclass(frozen=True)
class Settings:
    # Racine unique (GalWin, tests) : donne une valeur aux emplacements qui n'en ont pas.
    data: Path | None = None
    console_data: Path = None  # type: ignore[assignment]  # rempli par __post_init__
    instances: Path = None  # type: ignore[assignment]
    inbox: Path = None  # type: ignore[assignment]
    archives: Path | None = None
    # Secrets saisis dans la console : elle seule monte ce dossier et le lit (`console/secret_file.py`).
    console_secrets: Path = None  # type: ignore[assignment]
    # Sessions : fin après ce délai sans utilisation, et dans tous les cas ce nombre de jours après la connexion.
    session_idle_hours: float = 12
    session_max_days: float = 7
    # Attribut Secure du cookie : True / False forcent ; None = selon la requête (https, ou proxy de confiance).
    cookie_secure: bool | None = None
    # Adresse EXACTE du proxy inverse devant l'API : seul lui peut dicter l'adresse (X-Forwarded-For) et le schéma.
    trust_proxy: str = ""
    # Corbeille de la bibliothèque : une suppression reste restaurable ce nombre de jours (homelab#423). Sans effet dans
    # GalWin (`editor`), où seul le propriétaire la vide : voir `trash_expiry`.
    trash_days: float = 30
    # Rôle du processus (homelab#509) : `viewer`, le serveur, consulte et partage la bibliothèque reçue de GalWin, sans
    # aucune route qui modifie ses fichiers ni l'atelier ; `editor`, le moteur local de GalWin, a tout. Posé par le
    # lanceur de GalWin seulement : sans réglage, c'est `viewer`.
    role: Literal["viewer", "editor"] = "viewer"
    # Clé des secrets de la double authentification (homelab#419), 64 caractères hexadécimaux ; vide : pas proposée.
    # Hors de `repr` : elle ne doit apparaître dans aucun journal.
    totp_key: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        base = Path(self.data) if self.data else Path()
        defaults = {
            "console_data": base / ("console" if self.data else "data"),
            "instances": base / "instances",
            "inbox": base / "inbox",
            "archives": None if self.data else base / "archives",
            "console_secrets": base / "secrets",
        }
        for name, default in defaults.items():
            value = getattr(self, name) or default
            object.__setattr__(self, name, value.resolve() if value else None)

    @property
    def roots(self) -> Roots:
        return Roots(self.instances, self.inbox, self.archives)

    def check_writable(self, *, console: bool = False) -> None:
        """Au démarrage : chaque emplacement existe et accepte l'écriture. Sinon l'arrêt dit lequel, plutôt qu'une
        erreur de SQLite : Docker crée pour `root` un dossier de volume absent."""
        places = {
            "GALADRIEL_CONSOLE_DATA": self.console_data,
            "GALADRIEL_INSTANCES": self.instances,
            "GALADRIEL_INBOX": self.inbox,
            "GALADRIEL_ARCHIVES": self.archives,
            "GALADRIEL_CONSOLE_SECRETS": self.console_secrets if console else None,
        }
        problems = []
        for name, path in places.items():
            if path is None:
                continue
            try:
                path.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryFile(dir=path):
                    pass
            except OSError as e:
                problems.append(f"{name} : {path} n'est pas accessible en écriture ({e.strerror or e})")
        if problems:
            who = f" (uid {os.getuid()}, gid {os.getgid()})" if hasattr(os, "getuid") else ""
            raise SystemExit(
                "\n".join(problems) + f"\nCréer ces dossiers et les donner à l'utilisateur de Galadriel{who} : "
                "docs/installation.md"
            )

    @property
    def editor(self) -> bool:
        return self.role == "editor"

    @property
    def trash_expiry(self) -> float | None:
        """Jours avant que la corbeille se vide toute seule ; None dans GalWin : jamais."""
        return None if self.editor else self.trash_days

    @property
    def core_db(self) -> Path:
        return self.console_data / "core.db"

    @property
    def core_url(self) -> str:
        return sqlite_url(self.core_db)

    @property
    def geonames(self) -> Path:
        """Fichiers GeoNames téléchargés (cache) et leur base."""
        return self.data / "shared" / "geonames" if self.data else self.console_data / "geonames"

    @property
    def models(self) -> Path:
        """Modèles de reconnaissance des visages, téléchargés au premier usage (moteur local de GalWin)."""
        return self.data / "shared" / "models" if self.data else self.console_data / "models"

    @property
    def geo_url(self) -> str:
        return sqlite_url(self.geonames / "geonames.db")

    @classmethod
    def from_env(cls) -> Settings:
        def place(name: str) -> Path | None:
            value = os.environ.get(name, "").strip()
            return Path(value) if value else None

        return cls(
            data=place("GALADRIEL_DATA"),
            console_data=place("GALADRIEL_CONSOLE_DATA"),
            instances=place("GALADRIEL_INSTANCES"),
            inbox=place("GALADRIEL_INBOX"),
            archives=place("GALADRIEL_ARCHIVES"),
            console_secrets=place("GALADRIEL_CONSOLE_SECRETS"),
            session_idle_hours=float(os.environ.get("GALADRIEL_SESSION_IDLE_HOURS", "12")),
            session_max_days=float(os.environ.get("GALADRIEL_SESSION_DAYS", "7")),
            cookie_secure=_tri(os.environ.get("GALADRIEL_COOKIE_SECURE")),
            trust_proxy=os.environ.get("GALADRIEL_TRUST_PROXY", "").strip(),
            trash_days=float(os.environ.get("GALADRIEL_TRASH_DAYS", "30")),
            totp_key=os.environ.get("GALADRIEL_TOTP_KEY", "").strip(),
            role="editor" if os.environ.get("GALADRIEL_ROLE", "").strip().lower() == "editor" else "viewer",
        )
