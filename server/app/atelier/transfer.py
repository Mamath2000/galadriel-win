"""Transfert de la boîte d'arrivée vers l'atelier partagé avec le PC GalWin (homelab#507).

Quand l'instance a un poste GalWin, le serveur ne fait plus l'atelier : il **déplace** chaque fichier de la boîte
d'arrivée resté stable assez longtemps (`delay`, une heure par défaut, réglage du poste) dans l'atelier, que Syncthing
partage en envoi-réception avec le PC. C'est l'ouverture d'un lot (`Inbox.open`) : même nom de lot, même appariement
RAW et JPEG d'un même compte, noms portables Windows, jamais d'écrasement. Rien d'autre : ni `plan.json`, ni JSON de
photo, ni miniature (le PC est le seul à écrire ceux-là et calcule ses aperçus lui-même).

« Traiter maintenant » (`start`) lance le même transfert sans attendre le délai ; le délai de stabilité de 30 s reste.
Un transfert à la fois par instance (le verrou de la boîte d'arrivée, tenu par `Inbox.open`).
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime

from sqlalchemy import select

from ..db.core import SyncStation
from .inbox import Inbox

log = logging.getLogger("galadriel.transfer")

DELAY = 3600  # secondes : âge minimal d'un fichier pour le transfert automatique


def _iso(when: datetime) -> str:
    return when.isoformat(timespec="seconds")


def _now() -> str:
    return _iso(datetime.now(UTC))


class Transfer:
    def __init__(self, inbox: Inbox):
        self.inbox = inbox
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.last: dict | None = None  # dernier transfert qui a déplacé quelque chose, ou échoué

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def ready(self, min_age: float) -> bool:
        """Y a-t-il quelque chose à transférer ? Lecture rapide, sans ouvrir les images."""
        return any(lot.ready and not lot.error for lot in self.inbox.lots(min_age=min_age))

    def run(self, min_age: float, *, by: str = "auto") -> dict | None:
        """Un transfert, dans le fil de l'appelant ; rend son compte rendu, None s'il n'y avait rien à déplacer."""
        try:
            if not self.ready(min_age):
                return None
            result = self.inbox.open(min_age=min_age).to_dict()
        except ValueError:  # tout est encore en réception, ou illisible
            return None
        except OSError as e:
            log.exception("transfert vers l'atelier en échec")
            self.last = {"at": _now(), "by": by, "error": f"{type(e).__name__}: {e}"[:300]}
            return self.last
        self.last = {"at": _now(), "by": by, "error": None, **result}
        return self.last

    def start(self) -> bool:
        """« Traiter maintenant » : un transfert en tâche de fond, sans délai d'âge. False s'il en tourne déjà un."""
        with self._lock:
            if self.running:
                return False
            self._thread = threading.Thread(
                target=self.run, args=(0,), kwargs={"by": "now"}, name="galadriel-transfer", daemon=True
            )
            self._thread.start()
            return True

    def wait(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def status(self) -> dict:
        return {"running": self.running, "last": self.last}

    def waiting(self, delay: float) -> dict | None:
        """Ce qui attend dans la boîte d'arrivée (homelab#514), en nombres seulement ; `transfer_at` : heure à laquelle
        tous les fichiers en attente auront passé le délai. None si la boîte d'arrivée ne se lit pas."""
        try:
            w = self.inbox.waiting()
        except OSError:  # dossier retiré pendant la lecture (transfert en cours), disque absent
            return None
        at = None if w.last_at is None else _iso(datetime.fromtimestamp(w.last_at + delay, UTC))
        return {"receiving": w.receiving, "waiting": w.waiting, "unreadable": w.unreadable, "transfer_at": at}


class TransferLoop:
    """Dans le serveur : une fois par minute, le transfert automatique des instances ouvertes qui ont un poste GalWin
    (`sync_station`), chacune avec son délai."""

    def __init__(self, core, served, interval: float = 60):
        self.core = core
        self.served = served  # () -> list[Instance]
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="galadriel-transfers", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.poll()
            except Exception:  # noqa: BLE001 - le tour suivant réessaie
                log.exception("transfert automatique vers l'atelier en erreur")

    def poll(self) -> int:
        """Un tour ; rend le nombre d'instances dont quelque chose a été déplacé."""
        with self.core.session() as s:
            delays = {row.instance_id: row.transfer_delay for row in s.scalars(select(SyncStation))}
        moved = 0
        for instance in self.served():
            if instance.id not in delays or instance.frozen:  # sauvegarde en cours : au tour suivant
                continue
            if (done := instance.transfer.run(delays[instance.id])) and not done.get("error"):
                moved += 1
        return moved
