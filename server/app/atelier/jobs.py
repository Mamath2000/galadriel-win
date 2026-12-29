"""Ouverture d'un lot en tâche de fond, avec sa progression (homelab#475).

Un gros lot du téléphone (des centaines de photos) demande de lire chaque image, de la déplacer, de lire les EXIF pour
l'ordre par date, puis de préparer les vignettes de la mosaïque : l'écran Lots suit ces étapes au lieu d'attendre une
seule requête. Le lot est utilisable dès la fin de `dates` ; les vignettes se préparent ensuite, en parallèle, et une
vignette demandée par l'écran avant d'être prête est faite à la demande (écriture atomique, la dernière gagne).

État en mémoire, propre à l'instance (un objet par application d'instance) : il ne survit pas à un redémarrage, ce
qui ne perd rien (les fichiers déplacés le sont, les vignettes manquantes se refont à la demande).
"""

from __future__ import annotations

import os
import secrets
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .files import PhotoEntry

KEEP_SECONDS = 30 * 60  # tâche terminée encore montrée (compte rendu d'ouverture, retour sur l'écran)
RECENT = 24  # vignettes gardées pour la bande défilante
PHASES = ("waiting", "check", "move", "dates", "thumbs", "done", "error")


@dataclass
class Job:
    lot: str  # identifiant du lot dans la boîte d'arrivée
    name: str  # nom du lot
    id: str = field(default_factory=lambda: secrets.token_hex(6))
    phase: str = "waiting"
    done: int = 0
    total: int = 0
    result: dict | None = None  # compte rendu d'ouverture, dès que le lot est dans l'atelier
    atelier_lot: str | None = None  # identifiant du lot dans l'atelier (le mois le plus récent)
    atelier_lots: list[str] = field(default_factory=list)  # tous les lots alimentés, un par mois (homelab#480)
    error: str | None = None
    recent: list[dict] = field(default_factory=list)  # dernières vignettes prêtes, pour la bande à l'écran
    failed: int = 0  # vignettes impossibles à faire (fichier illisible) : refaites à la demande
    started: float = field(default_factory=time.time)
    finished: float | None = None

    @property
    def running(self) -> bool:
        return self.phase not in ("done", "error")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "lot": self.lot,
            "name": self.name,
            "phase": self.phase,
            "done": self.done,
            "total": self.total,
            "result": self.result,
            "atelier_lot": self.atelier_lot,
            "atelier_lots": self.atelier_lots,
            "error": self.error,
            "failed": self.failed,
            "recent": list(self.recent),
            "running": self.running,
        }


class Jobs:
    def __init__(self, workers: int | None = None, clock: Callable[[], float] = time.time):
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._pool: ThreadPoolExecutor | None = None
        self.workers = workers or max(1, min(4, (os.cpu_count() or 2) - 1))
        self.clock = clock

    def list(self) -> list[dict]:
        now = self.clock()
        with self._lock:
            for k, j in list(self._jobs.items()):
                if j.finished and now - j.finished > KEEP_SECONDS:
                    del self._jobs[k]
            return [j.to_dict() for j in sorted(self._jobs.values(), key=lambda j: j.started)]

    def placing(self) -> bool:
        """Une ouverture déplace des photos dans l'atelier, ou ne les a pas encore toutes inscrites au plan."""
        with self._lock:
            return any(j.phase not in ("thumbs", "done", "error") for j in self._jobs.values())

    def start(self, lot: str, name: str, work: Callable[[Job], None]) -> Job:
        """Lance `work(job)` dans un fil à part ; `ValueError` si ce lot est déjà en cours d'ouverture."""
        with self._lock:
            old = self._jobs.get(lot)
            if old and old.running:
                raise ValueError("ouverture déjà en cours")
            job = self._jobs[lot] = Job(lot, name)
        threading.Thread(target=self._run, args=(job, work), daemon=True, name=f"atelier-open-{lot}").start()
        return job

    def _run(self, job: Job, work: Callable[[Job], None]) -> None:
        try:
            work(job)
            with self._lock:
                job.phase = "done"  # les compteurs de la dernière étape restent affichés
        except Exception as e:  # tout échec est montré à l'écran ; le lot ouvert reste ouvert
            with self._lock:
                job.error = str(e) or e.__class__.__name__
                job.phase = "error"
        finally:
            job.finished = self.clock()

    def step(self, job: Job, phase: str, done: int = 0, total: int = 0) -> None:
        assert phase in PHASES
        with self._lock:
            job.phase, job.done, job.total = phase, done, total

    def peek(self, job: Job, src: str) -> None:
        """Ajoute à la bande une vignette donnée en `data:` (image pas encore dans l'atelier)."""
        with self._lock:
            job.recent = [*job.recent, {"id": secrets.token_hex(6), "src": src}][-RECENT:]

    def thumbs(self, job: Job, entries: list[PhotoEntry], make: Callable[[PhotoEntry], object]) -> None:
        """Vignettes du lot, plusieurs à la fois ; une vignette impossible est comptée, sans arrêter les autres."""
        self.step(job, "thumbs", 0, len(entries))
        if not entries:
            return
        with self._lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(self.workers, thread_name_prefix="atelier-thumb")
            pool = self._pool

        def one(e: PhotoEntry) -> None:
            try:
                make(e)
            except Exception:
                with self._lock:
                    job.failed += 1
            else:
                with self._lock:
                    job.recent = [*job.recent, {"id": e.id, "v": e.version}][-RECENT:]
            with self._lock:
                job.done += 1

        for f in [pool.submit(one, e) for e in entries]:
            f.result()
