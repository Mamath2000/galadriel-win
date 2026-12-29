"""Import des lieux GeoNames demandé depuis l'interface (moteur local de GalWin), en tâche de fond."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from ..db import Database
from . import geonames

log = logging.getLogger("galadriel.geo")

COUNTRIES = ["FR"]


class ImportJob:
    """Un seul import à la fois ; `error` : pourquoi le dernier a échoué, None sinon."""

    def __init__(self, db: Database, cache: Path) -> None:
        self.db, self.cache = db, cache
        self.error: str | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            self.error = None
            self._thread = threading.Thread(target=self._run, name="geonames", daemon=True)
            self._thread.start()

    def wait(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self) -> None:
        try:
            geonames.load(self.db, self.cache, COUNTRIES)
        except OSError as e:
            log.warning("lieux GeoNames non téléchargés : %s", e)
            self.error = "lieux non téléchargés : vérifier la connexion à Internet"
        except Exception:
            log.exception("import des lieux GeoNames")
            self.error = "import des lieux impossible, voir le journal"
