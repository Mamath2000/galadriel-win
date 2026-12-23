"""Vérifie `syncthing.py` avec deux vrais Syncthing locaux (homelab#507) : dossiers temporaires, aucun accès réseau.

    python client/galwin/syncthing_selftest.py

A joue le PC, B le serveur. Contrôle : démarrage et arrêt propres, appairage par ID, dossier envoyé de A vers B,
mise en pause (rien ne part), reprise, et surtout qu'une suppression sur B (réception seule) ne revient pas
effacer le fichier de A."""

from __future__ import annotations

import socket
import sys
import tempfile
import time
from pathlib import Path

from common import find_syncthing, utf8_console
from syncthing import Syncthing


def free_tcp() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait(what: str, cond, timeout: float = 90) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.5)
    raise SystemExit(f"Délai dépassé : {what}")


def main() -> int:
    utf8_console()
    if not find_syncthing():
        print("Syncthing absent (python client/poc/fetch_tools.py) : essai ignoré.")
        return 0
    with tempfile.TemporaryDirectory(prefix="galwin-st-") as tmp:
        tmp = Path(tmp)
        pa, pb = free_tcp(), free_tcp()
        a, b = Syncthing(tmp / "a"), Syncthing(tmp / "b")
        try:
            ida, idb = a.start(), b.start()
            assert ida != idb and len(ida) > 50
            print("OK démarrage de deux instances, ID distincts")
            a.isolate(pa)
            b.isolate(pb)
            a.add_device(idb, "serveur", [f"tcp://127.0.0.1:{pb}"])
            b.add_device(ida, "pc", [f"tcp://127.0.0.1:{pa}"])
            src, dst = tmp / "pc" / "arrivee", tmp / "srv" / "arrivee"
            src.mkdir(parents=True)
            dst.mkdir(parents=True)
            a.add_folder("t-inbox", "Arrivée", src, "sendonly", [idb])
            b.add_folder("t-inbox", "Arrivée", dst, "receiveonly", [ida])
            wait("connexion A-B", lambda: a.connected(idb) and b.connected(ida))
            print("OK appairage par ID, appareils connectés")

            (src / "scan été 1.jpg").write_bytes(b"1" * 2000)
            wait("réception du fichier 1", lambda: (dst / "scan été 1.jpg").is_file())
            print("OK fichier reçu (nom accentué)")

            a.set_paused("t-inbox", True)
            (src / "scan 2.jpg").write_bytes(b"2" * 2000)
            time.sleep(8)
            assert not (dst / "scan 2.jpg").exists(), "dossier en pause : rien ne doit partir"
            print("OK pause : le nouveau fichier ne part pas")
            a.set_paused("t-inbox", False)
            wait("reprise", lambda: (dst / "scan 2.jpg").is_file())
            print("OK reprise : le fichier part")

            (dst / "scan été 1.jpg").unlink()  # le serveur « déplace vers l'atelier »
            b.rescan("t-inbox")
            time.sleep(8)
            assert (src / "scan été 1.jpg").is_file(), "la suppression côté réception seule ne doit pas remonter"
            print("OK suppression côté réception seule : le fichier du PC reste")
            assert a.folder_status("t-inbox")["state"] in ("idle", "scanning", "syncing")
        finally:
            a.stop()
            b.stop()
        assert not a.running and not b.running
        print("OK arrêt propre")
    print("\nG3 Syncthing : OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
