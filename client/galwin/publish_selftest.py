"""Essai de l'envoi d'une publication (homelab#537) : faux Syncthing, horloge factice, ni réseau ni attente.

    python client/galwin/publish_selftest.py

Contrôle ce que l'écran montre quand le serveur ne reçoit pas tout : jamais « 100 % », ce qui attend et pourquoi. Avec
de vrais Syncthing : `publication` de `syncthing_selftest.py`."""

from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace

import publish
import station
from common import utf8_console

PAIRING = SimpleNamespace(library_id="galadriel.test.library", server_device_id="SERVEUR")
DENIED = {"errors": 8, "cause": "denied", "deleted": 0, "changed": 0}
DELETED = {"errors": 0, "cause": None, "deleted": 8, "changed": 0}


class Clock:
    """`time` de `publish.py` : le temps n'avance que pendant les attentes."""

    now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class Case:
    """Un envoi : `script(secondes)` rend (état, connecté, pourcentage, éléments en attente)."""

    def __init__(self, script, problem=None, names=("2025", "2025/a.jpg")) -> None:
        self.script, self.problem, self.names = script, problem, list(names)
        self.clock = publish.time = Clock()
        self.start, self.asked, self.paused = self.clock.now, 0, []
        self.seen: list[tuple[float, dict]] = []  # ce que l'écran a montré
        self.publisher = publish.Publisher(Path(tempfile.gettempdir()), None, self, None)

    # --- Syncthing ---
    def _now(self) -> tuple:
        return self.script(self.clock.now - self.start)

    def set_paused(self, folder: str, paused: bool) -> None:
        self.paused.append(paused)

    def rescan(self, folder: str) -> None:
        pass

    def folder_status(self, folder: str) -> dict:
        self.seen.append((self.clock.now - self.start, self.publisher.status()))
        return {"state": self._now()[0], "globalBytes": 1, "inSyncBytes": 1}

    def connected(self, device: str) -> bool:
        return self._now()[1]

    def completion(self, folder: str, device: str) -> tuple[float, int]:
        return self._now()[2:]

    def first_needed(self, folder: str, device: str, limit: int) -> list[str]:
        return self.names[:limit]

    # --- serveur ---
    def get(self, path: str, timeout: float = 60) -> dict:
        self.asked += 1
        if isinstance(self.problem, Exception):
            raise self.problem
        return {"station": {"library_problem": self.problem} if self.problem else {}}

    def send(self) -> str:
        """Le message d'abandon, vide si l'envoi a abouti ; le dossier est toujours remis en pause."""
        try:
            self.publisher._send(self, PAIRING)
            out = ""
        except publish.Postponed as e:
            out = str(e)
        assert self.paused == [False, True], self.paused
        return out

    def alert(self) -> tuple[float, dict]:
        return next((t, s["stuck"]) for t, s in self.seen if s["stuck"])


def main() -> int:
    utf8_console()
    before = publish.time
    try:
        # relecture : Syncthing dit 100 % d'après l'état d'avant la pause ; puis l'envoi avance et finit
        def normal(t):
            return ("scanning", True, 100.0, 0) if t < 300 else ("idle", True, min(100.0, t / 4), 0 if t >= 400 else 5)

        c = Case(normal)
        assert c.send() == ""
        assert all(s["progress"] is None for t, s in c.seen if t <= 300), "pas de pourcentage pendant la relecture"
        assert all(s["progress"] < 100 for t, s in c.seen if 302 < t <= 400), "100 % avant la fin"
        assert not any(s["stuck"] for _, s in c.seen), "une longue relecture n'est pas un envoi bloqué"
        print("OK envoi normal : 100 % seulement quand le serveur a tout")

        for done in (99.953, 100.0, 95.0):  # reliquat < 0,05 % ; fichier vide seul ; suppression seule
            c = Case(lambda t, d=done: ("idle", True, d, 8), DELETED)
            message = c.send()
            assert max(s["progress"] for _, s in c.seen if s["progress"] is not None) < 100, done
            at, stuck = c.alert()
            assert publish.ALERT <= at <= publish.ALERT + 3 * publish.POLL and stuck["waiting"] == 8, (at, stuck)
            assert stuck["names"] == ["2025", "2025/a.jpg"] and "8 éléments supprimés" in stuck["causes"][0], stuck
            assert "8 éléments (2025, 2025/a.jpg…)" in message and "supprimés" in message, message
            assert c.clock.now - c.start < publish.STALL + 10 and c.asked < publish.STALL / publish.ASK + 5
        print("OK reliquat : jamais 100 %, alerte après une minute, abandon qui nomme ce qui attend")

        c = Case(lambda t: ("idle", True, 40.0, 8), DENIED)
        message = c.send()
        assert "8 éléments : il n'a pas le droit d'écrire" in c.alert()[1]["causes"][0] and "droit d'écrire" in message
        print("OK dossier non inscriptible sur le serveur : la cause est affichée")

        # réparé sur le serveur au bout de 5 minutes : l'alerte disparaît et l'envoi finit seul
        c = Case(lambda t: ("idle", True, 99.99, 1) if t < 300 else ("idle", True, 100.0, 0), DELETED)
        assert c.send() == "" and c.alert() and c.seen[-1][1]["stuck"] is None
        print("OK réparé pendant l'envoi : la publication finit")

        c = Case(lambda t: ("idle", False, 100.0, 0), station.Unreachable("HTTP 502"))
        message = c.send()
        assert "ne répond pas" in message and "injoignable" in message, message
        c = Case(lambda t: ("idle", True, 50.0, 1), names=["a.jpg"])  # serveur trop ancien pour donner la cause
        assert "un élément (a.jpg)." in c.send() and c.alert()[1]["causes"] == []
        print("OK serveur éteint, ou trop ancien pour dire pourquoi")
    finally:
        publish.time = before
    print("\nPublication, envoi : OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
