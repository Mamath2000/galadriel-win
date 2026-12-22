"""Occupation du disque, mesurée en tâche de fond : parcourir des dizaines de milliers de fichiers prend des secondes,
une page ne les attend pas. Sert à la console (par instance) et à l'état d'une instance (par dossier)."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .auth.sessions import utcnow


def tree_size(root: Path) -> int:
    """Octets occupés par un dossier. Les liens symboliques ne sont pas suivis ; un fichier disparu entre-temps est
    ignoré."""
    total, stack = 0, [str(root)]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for e in entries:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


@dataclass(frozen=True)
class Measure:
    size: int
    at: datetime


class Usage:
    """Mesures gardées par clé (une instance, un dossier) ; `path_of` donne les dossiers d'une clé. Une mesure
    sert `ttl` avant d'être refaite."""

    def __init__(self, path_of: Callable[[str], list[Path]], ttl: timedelta = timedelta(minutes=10)):
        self.path_of, self.ttl = path_of, ttl
        self._measures: dict[str, Measure] = {}
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def get(self, ids: list[str]) -> dict[str, Measure]:
        """Les mesures connues, même anciennes ; relance une mesure pour celles qui manquent ou ont expiré."""
        with self._lock:
            known = {i: self._measures[i] for i in ids if i in self._measures}
            limit = utcnow() - self.ttl
            stale = [i for i in ids if i not in known or known[i].at < limit]
            if stale and not self.running:
                self._thread = threading.Thread(
                    target=self._measure, args=(stale,), name="galadriel-usage", daemon=True
                )
                self._thread.start()
            return known

    def forget(self, instance_id: str) -> None:
        with self._lock:
            self._measures.pop(instance_id, None)

    def _measure(self, ids: list[str]) -> None:
        for i in ids:
            measure = Measure(sum(tree_size(p) for p in self.path_of(i)), utcnow())
            with self._lock:
                self._measures[i] = measure

    def wait(self, timeout: float = 10) -> None:
        """Attend la fin de la mesure en cours (tests)."""
        if self._thread is not None:
            self._thread.join(timeout)
