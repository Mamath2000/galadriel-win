"""Réglages de GalWin (homelab#506) : `<home>/config.json`, `<home>` = `%LOCALAPPDATA%\\GalWin` par défaut.

    {"library": "W:\\\\Nos Photos", "owner": "proprietaire", "port": 0,
     "archive_mode": "both", "remote_url": "https://…", "remote_user": "proprietaire"}

`library` absent : la bibliothèque est `<home>/data/instances/galwin/library`. `port` 0 : un port libre."""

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
    remote_url: str | None = None  # serveur de l'archive, ex. https://photos.example.org
    remote_user: str | None = None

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
