"""Scan lancé en tâche de fond par l'API : un seul à la fois par bibliothèque, progression consultable. Le nombre de
scans menés en même temps par le serveur est plafonné (`ScanSlots`, homelab#459)."""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from .. import fsutil
from .scanner import Scanner, ScanReport, ScanStats

log = logging.getLogger("galadriel.scanner")

REPORTED = 2000  # photos nommées par catégorie dans le rapport ; les nombres, eux, sont complets


class ScanSlots:
    """Places de scan du serveur, communes à toutes les instances : lire et réduire des milliers de photos occupe le
    disque et les processeurs, deux familles ne doivent pas le faire en même temps."""

    def __init__(self, count: int | Callable[[], int] = 1):
        """`count` : le plafond, ou de quoi le lire : il se change dans la console, sans redémarrage."""
        self._limit = count if callable(count) else lambda: count
        self._busy = 0
        self._free = threading.Condition()

    def _take(self) -> None:
        with self._free:
            while self._busy >= max(1, self._limit()):
                self._free.wait(1.0)  # réveillé par une place rendue, ou relit le plafond
            self._busy += 1

    def _give_back(self) -> None:
        with self._free:
            self._busy -= 1
            self._free.notify()

    @contextmanager
    def hold(self, write_lock: threading.Lock) -> Iterator[None]:
        """Une place **et** le verrou d'écriture de la bibliothèque, jamais l'un gardé en attendant l'autre : un scan
        qui attend son tour ne bloque pas les écritures de son instance, et un scan qui attend une longue écriture de
        son instance ne prend pas la place d'une autre."""
        while True:
            self._take()
            if write_lock.acquire(blocking=False):
                break
            self._give_back()
            time.sleep(0.2)
        try:
            yield
        finally:
            write_lock.release()
            self._give_back()


class ScanJob:
    def __init__(
        self,
        factory: Callable[[], Scanner],
        write_lock: threading.Lock,
        slots: ScanSlots | None = None,
        *,
        name: str = "",
        report: Path | None = None,
    ):
        self.after: Callable[[], None] | None = None  # appelé après un scan réussi, verrou rendu
        self._factory = factory
        self._slots = slots or ScanSlots()
        self._name = name  # instance, pour les journaux
        self._report = report  # où garder ce que le dernier scan a trouvé, pour le consulter après un redémarrage
        self._waiting = False
        self._write_lock = write_lock  # celui de la bibliothèque scannée : pas de scan pendant une écriture
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stats: ScanStats | None = None
        self._error: str | None = None
        self._scanned_at: str | None = self.report()["scanned_at"]  # dernier scan, connu aussi après un redémarrage

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        """Lance un scan ; faux si un scan est déjà en cours."""
        with self._lock:
            if self.running:
                return False
            self._stats, self._error, self._waiting = None, None, True
            self._thread = threading.Thread(target=self._run, name="galadriel-scan", daemon=True)
            self._thread.start()
            return True

    def _run(self) -> None:
        try:
            with self._slots.hold(self._write_lock):
                self._waiting = False
                scanner = self._factory()
                self._stats = scanner.scan(progress=self._progress)
                self._scanned_at = self._stats.finished_at
                self._keep(scanner.report, self._stats)
            if self.after is not None:
                self.after()
        except Exception as e:  # noqa: BLE001 - l'erreur est rapportée par status()
            log.exception("scan en échec (instance %s)", self._name or "?")
            self._error = str(e)
        finally:
            self._waiting = False

    def _progress(self, stats: ScanStats) -> None:
        self._stats = stats

    def _keep(self, found: ScanReport, stats: ScanStats) -> None:
        """Garde le rapport. Un scan qui n'a rien trouvé n'efface pas celui d'avant : seule sa date change."""
        if self._report is None:
            return
        kinds = {k: getattr(found, k) for k in ("added", "updated", "renamed", "missing", "folders")}
        report = {**self.report(), "scanned_at": stats.finished_at, "seen": stats.seen, "errors": stats.errors}
        if found:
            report["found"] = {
                "at": stats.finished_at,
                "trash": found.trash,
                "counts": {k: len(v) for k, v in kinds.items()},
                **{k: v[:REPORTED] for k, v in kinds.items()},
            }
        try:
            tmp = self._report.with_name(f".{self._report.name}.tmp")
            tmp.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
            fsutil.replace(tmp, self._report)
        except OSError:
            log.exception("rapport de scan non écrit")

    def report(self) -> dict:
        """`scanned_at`, `seen` et `errors` du dernier scan, `found` : ce qu'a trouvé le dernier qui a trouvé
        quelque chose."""
        try:
            raw = json.loads(self._report.read_text(encoding="utf-8")) if self._report else {}
        except (OSError, ValueError):
            raw = {}
        empty = {"scanned_at": None, "seen": 0, "errors": [], "found": None}
        return {**empty, **raw} if isinstance(raw, dict) else empty

    def wait(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def status(self) -> dict:
        return {
            "running": self.running,
            # lancé, mais pas commencé : scan d'une autre instance ou écriture en cours dans celle-ci
            "waiting": self.running and self._waiting,
            "stats": self._stats.as_dict() if self._stats else None,
            "error": self._error,
            "scanned_at": self._scanned_at,
        }
