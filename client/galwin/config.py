"""Réglages de GalWin (homelab#506) : `<home>/config.json`, `<home>` = `%LOCALAPPDATA%\\GalWin` par défaut.

    {"library": "W:\\\\Nos Photos", "owner": "proprietaire", "port": 0,
     "archive_mode": "both", "remote_url": "https://…", "remote_user": "proprietaire",
     "atelier": null, "station_name": null, "server_addresses": null, "process_on_start": true}

`library`, `inbox`, `atelier` et `archive` sont choisis à l'installation, dans la fenêtre (`firstrun.py`) ; `setup_done`
passe à vrai une fois l'étape du serveur faite ou remise à plus tard. Absents (ancienne config) :
`<home>/data/instances/galwin/library`, `<home>/data/inbox/galwin` (boîte d'arrivée),
`<home>/data/inbox/galwin/.atelier` (le dossier que Syncthing partage avec le serveur, homelab#507) et
`<home>/data/instances/galwin/archive`. `port` 0 : un port libre.
`remote_user` ne sert qu'à l'appairage (`station.py pair`) : aucun mot de passe n'est gardé, juste un jeton de poste.
`server_addresses` : adresses Syncthing du serveur (ex. `["tcp://serveur:22000"]`), sinon la découverte de Syncthing.
`process_on_start` : au lancement, demande au serveur de transférer tout de suite la boîte d'arrivée vers l'atelier."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

from common import IS_WIN

INSTANCE = "galwin"
ARCHIVE_MODES = ("local", "remote", "both")


def default_home() -> Path:
    if IS_WIN:
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "GalWin"
    return Path.home() / ".local" / "share" / "galwin"


def clean_path(raw: str | Path) -> Path:
    """`"W:\\Nos Photos\\"` donné par PowerShell arrive sous la forme `W:\\Nos Photos"` : retire guillemet et `\\`."""
    return Path(str(raw).strip().strip('"').rstrip("\\")).expanduser()


@dataclass
class Config:
    library: str | None = None
    owner: str = "proprietaire"
    port: int = 0
    archive_mode: str = "local"  # local | remote | both (homelab#507) : où vit l'archive (originaux, RAW)
    remote_url: str | None = None  # le serveur Galadriel, ex. https://photos.example.org
    remote_user: str | None = None  # compte propriétaire, pour l'appairage seulement
    atelier: str | None = None  # dossier atelier partagé avec le serveur (homelab#507)
    station_name: str | None = None  # nom du PC vu du serveur ; défaut : nom de l'hôte
    server_addresses: list[str] | None = None  # adresses Syncthing du serveur ; défaut : découverte
    process_on_start: bool = True  # « traiter maintenant » au lancement
    inbox: str | None = None  # boîte d'arrivée locale : on y dépose des photos à trier
    archive: str | None = None  # dossier des originaux, RAW et JSON après export
    setup_done: bool = False  # installation terminée (dossiers choisis, serveur relié ou remis à plus tard)

    @staticmethod
    def file(home: Path) -> Path:
        return home / "config.json"

    @classmethod
    def load(cls, home: Path) -> Config:
        f = cls.file(home)
        if not f.is_file():
            return cls()
        try:
            raw = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise SystemExit(f"{f} illisible ({e}) : corriger ou supprimer le fichier.") from None
        if not isinstance(raw, dict):
            raise SystemExit(f"{f} : un objet JSON est attendu.")
        known = {k: v for k, v in raw.items() if k in cls.__dataclass_fields__}
        if "setup_done" not in raw:  # config d'avant l'écran d'installation : déjà en service
            known["setup_done"] = True
        cfg = cls(**known)
        if cfg.archive_mode not in ARCHIVE_MODES:
            raise SystemExit(f"{f} : archive_mode doit valoir {' | '.join(ARCHIVE_MODES)}.")
        return cfg

    def save(self, home: Path) -> None:
        home.mkdir(parents=True, exist_ok=True)
        tmp = self.file(home).with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.file(home))

    def library_path(self) -> Path | None:
        return clean_path(self.library).resolve() if self.library else None

    def atelier_path(self) -> Path | None:
        return clean_path(self.atelier).resolve() if self.atelier else None

    def inbox_path(self) -> Path | None:
        return clean_path(self.inbox).resolve() if self.inbox else None

    def archive_path(self) -> Path | None:
        return clean_path(self.archive).resolve() if self.archive else None

    @property
    def folders_chosen(self) -> bool:
        """Les dossiers de l'installation sont réglés (ou la config date d'avant l'écran d'installation)."""
        return self.setup_done or bool(self.library and self.inbox and self.atelier and self.archive)
