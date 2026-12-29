"""Version de Galadriel : `server/pyproject.toml`, source unique, copié à côté de `app/` dans l'image et dans GalWin."""

from __future__ import annotations

import tomllib
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def app_version() -> str | None:
    try:
        with (Path(__file__).resolve().parents[1] / "pyproject.toml").open("rb") as f:
            return tomllib.load(f)["project"]["version"]
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return None  # la version n'est qu'affichée : ne jamais empêcher la connexion
