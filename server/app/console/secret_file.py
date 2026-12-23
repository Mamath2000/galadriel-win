"""Secrets saisis dans la console : compte SMTP et clé de l'API de Syncthing.

Un fichier JSON en mode 600, dans un dossier (`GALADRIEL_CONSOLE_SECRETS`) que seule la console monte : Galadriel,
exposé, lit la base commune et n'a donc aucun moyen de les voir.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from .. import fsutil


class SecretFile:
    def __init__(self, folder: Path):
        self.path = folder / "console.json"
        self._lock = threading.Lock()
        self._data = self._read()

    def _read(self) -> dict[str, dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
            # jamais écrasé : c'est au gestionnaire de le corriger, ou de l'effacer pour tout ressaisir
            raise SystemExit(f"{self.path} est illisible : le corriger, ou l'effacer et ressaisir ces réglages")
        return data

    def get(self, name: str) -> dict:
        return dict(self._data.get(name, {}))

    def put(self, name: str, values: dict) -> None:
        """Remplace un bloc ; vide, il est effacé."""
        with self._lock:
            data = {**self._data, name: values}
            if not values:
                del data[name]
            tmp = self.path.with_name(".console.json.tmp")
            tmp.unlink(missing_ok=True)  # reste d'un arrêt brutal
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            fsutil.replace(tmp, self.path)
            self._data = data
