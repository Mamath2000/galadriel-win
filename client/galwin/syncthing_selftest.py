"""Vérifie `syncthing.py` avec deux vrais Syncthing locaux (homelab#507) : dossiers temporaires, aucun accès réseau.

    python client/galwin/syncthing_selftest.py

A joue le PC, B le serveur. Contrôle : démarrage et arrêt propres, appairage par ID, dossier envoyé de A vers B,
mise en pause (rien ne part), reprise, et surtout qu'une suppression sur B (réception seule) ne revient pas
effacer le fichier de A. Puis `chain` (téléphone, arrivée, atelier, PC), `atelier` (envoi-réception, versionnage,
motifs ignorés, PC réinstallé) et `publication` (dossier supprimé sur le serveur)."""

from __future__ import annotations

import os
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import publish
from common import find_syncthing, utf8_console
from station import ATELIER_IGNORES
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


def chain(tmp: Path) -> None:
    """Téléphone (envoi seul) -> arrivée du serveur (réception seule) ; le serveur déplace dans l'atelier
    (envoi-réception avec le PC, qui peut être éteint). Le téléphone garde ses photos ; rien ne revient."""
    pp, ps, pc = free_tcp(), free_tcp(), free_tcp()
    phone, srv, pcs = Syncthing(tmp / "p"), Syncthing(tmp / "s"), Syncthing(tmp / "c")
    try:
        idp, ids, idc = phone.start(), srv.start(), pcs.start()
        for st, port in ((phone, pp), (srv, ps), (pcs, pc)):
            st.isolate(port)
        phone.add_device(ids, "serveur", [f"tcp://127.0.0.1:{ps}"])
        srv.add_device(idp, "tel", [f"tcp://127.0.0.1:{pp}"])
        srv.add_device(idc, "pc", [f"tcp://127.0.0.1:{pc}"])
        pcs.add_device(ids, "serveur", [f"tcp://127.0.0.1:{ps}"])
        dp, ds, da, dc = tmp / "tel", tmp / "srv-inbox", tmp / "c-srv-atelier", tmp / "c-pc-atelier"
        for d in (dp, ds, da, dc):
            d.mkdir(parents=True)
        phone.add_folder("c-tel", "Scans", dp, "sendonly", [ids])
        srv.add_folder("c-tel", "Scans", ds, "receiveonly", [idp])  # le PC n'en fait pas partie
        srv.add_folder("c-atelier", "Atelier", da, "sendreceive", [idc], trash_days=30)
        pcs.add_folder("c-atelier", "Atelier", dc, "sendreceive", [ids])

        pcs.stop()  # PC éteint
        (dp / "a.jpg").write_bytes(b"a" * 3000)
        wait("tel -> serveur, PC éteint", lambda: (ds / "a.jpg").is_file())
        print("OK chaîne : le téléphone se synchronise avec le serveur PC éteint")

        (da / "lot").mkdir()
        os.link(ds / "a.jpg", da / "lot" / "a.jpg")  # le transfert du serveur : lien dur puis suppression
        (ds / "a.jpg").unlink()
        srv.rescan("c-tel")
        srv.rescan("c-atelier")
        pcs.start()
        wait("serveur -> PC (atelier)", lambda: (dc / "lot" / "a.jpg").is_file(), 120)
        print("OK chaîne : le PC rallumé reçoit l'atelier où le serveur a déplacé la photo")

        time.sleep(8)
        assert (dp / "a.jpg").is_file(), "le déplacement côté serveur ne doit pas effacer le téléphone"
        assert not (ds / "a.jpg").exists(), "la photo déplacée ne doit pas revenir dans l'arrivée"
        print("OK chaîne : le téléphone garde sa photo, rien ne revient dans l'arrivée")

        (dp / "b.jpg").write_bytes(b"b" * 3000)
        wait("photo suivante", lambda: (ds / "b.jpg").is_file(), 120)
        assert not (dc / "b.jpg").exists() and not list(dc.rglob("b.jpg")), "l'arrivée n'est pas partagée avec le PC"
        print("OK chaîne : les photos suivantes arrivent au serveur, pas au PC tant qu'elles n'ont pas été transférées")
    finally:
        for st in (phone, srv, pcs):
            st.stop()


def atelier(tmp: Path) -> None:
    """Atelier entier dans un dossier en envoi-réception (serveur <-> PC) : reprise d'un PC reparti de zéro."""
    ps, pc, pn = free_tcp(), free_tcp(), free_tcp()
    srv, pcs = Syncthing(tmp / "as"), Syncthing(tmp / "ac")
    new = Syncthing(tmp / "an")  # le PC réinstallé : autre base, autre identifiant
    try:
        ids, idc = srv.start(), pcs.start()
        srv.isolate(ps)
        pcs.isolate(pc)
        srv.add_device(idc, "pc", [f"tcp://127.0.0.1:{pc}"])
        pcs.add_device(ids, "serveur", [f"tcp://127.0.0.1:{ps}"])
        da, dc = tmp / "srv-atelier", tmp / "pc-atelier"
        (da / "lot").mkdir(parents=True)
        dc.mkdir()
        srv.add_folder("a-atelier", "Atelier", da, "sendreceive", [idc], trash_days=30)
        pcs.add_folder("a-atelier", "Atelier", dc, "sendreceive", [ids])
        for st in (srv, pcs):
            st.set_ignores("a-atelier", ATELIER_IGNORES)
        assert pcs.ignores("a-atelier") == ATELIER_IGNORES

        (da / "lot" / "x.jpg").write_bytes(b"x" * 3000)  # le serveur dépose un lot
        wait("serveur -> PC (lot)", lambda: (dc / "lot" / "x.jpg").is_file())
        (dc / "plan.json").write_text('{"groups": 1}', encoding="utf-8")  # le PC travaille
        (dc / "lot" / "x.json").write_text("{}", encoding="utf-8")
        (dc / ".plan.json.ab12cd.tmp").write_text("{}", encoding="utf-8")  # écriture atomique en cours du moteur
        wait("PC -> serveur (plan, json)", lambda: (da / "plan.json").is_file() and (da / "lot" / "x.json").is_file())
        time.sleep(3)
        assert not (da / ".plan.json.ab12cd.tmp").exists(), "les temporaires du moteur ne partent pas"
        print("OK atelier : le serveur dépose un lot, le PC y écrit son plan, tout est répliqué ; temporaires ignorés")

        (dc / "lot" / "x.jpg").unlink()  # l'export déplace l'original vers l'archive
        wait("suppression propagée", lambda: not (da / "lot" / "x.jpg").exists())
        kept = list((da / ".stversions").rglob("x*.jpg"))
        assert kept, "versionnage en corbeille : l'original supprimé doit rester dans .stversions"
        print("OK atelier : la suppression de l'export se propage ; l'original reste dans .stversions du serveur")

        pcs.stop()  # le PC est réinstallé : dossier effacé, nouvelle base, nouvel identifiant

        shutil.rmtree(dc)
        dc.mkdir()
        idn = new.start()
        new.isolate(pn)
        srv.remove_device(idc)
        srv.add_device(idn, "pc", [f"tcp://127.0.0.1:{pn}"])
        new.add_device(ids, "serveur", [f"tcp://127.0.0.1:{ps}"])
        srv.add_folder("a-atelier", "Atelier", da, "sendreceive", [idn], trash_days=30)
        new.add_folder("a-atelier", "Atelier", dc, "sendreceive", [ids])
        wait("reprise à zéro", lambda: (dc / "plan.json").is_file() and (dc / "lot" / "x.json").is_file(), 120)
        assert (dc / "plan.json").read_text(encoding="utf-8") == '{"groups": 1}'
        assert (da / "plan.json").is_file() and (da / "lot" / "x.json").is_file(), "le serveur ne doit rien perdre"
        print("OK atelier : PC reparti de zéro (nouvel identifiant) : plan et JSON reviennent, le serveur est intact")
    finally:
        for st in (srv, pcs, new):
            st.stop()


def publication(tmp: Path) -> None:
    """Un dossier supprimé directement sur le serveur (homelab#537) : la publication ne finit pas, le dit et nomme ce
    qui attend ; rien n'est annulé sur le serveur. L'annulation faite, elle finit seule."""
    ps, pc = free_tcp(), free_tcp()
    srv, pcs = Syncthing(tmp / "ps"), Syncthing(tmp / "pc")
    kept = publish.POLL, publish.ALERT, publish.ASK, publish.STALL
    try:
        ids, idc = srv.start(), pcs.start()
        srv.isolate(ps)
        pcs.isolate(pc)
        srv.add_device(idc, "pc", [f"tcp://127.0.0.1:{pc}"])
        pcs.add_device(ids, "serveur", [f"tcp://127.0.0.1:{ps}"])
        dc, ds = tmp / "pc-library", tmp / "srv-library"
        (dc / "2024").mkdir(parents=True)
        (dc / "2025").mkdir()
        ds.mkdir()
        (dc / "2024" / "a.jpg").write_bytes(b"a" * 9_000_000)
        (dc / "2025" / "b.jpg").write_bytes(b"b" * 900)  # 0,01 % du total : « 100,0 % » une fois arrondi
        pcs.add_folder("p-library", "Bibliothèque", dc, "sendonly", [ids], paused=True)
        srv.add_folder("p-library", "Bibliothèque", ds, "receiveonly", [idc], trash_days=30)
        wait("connexion", lambda: pcs.connected(ids))

        class Api:
            def get(self, path: str, timeout: float = 60) -> dict:
                got = srv.folder_status("p-library")
                deleted = {"errors": 0, "cause": None, "deleted": got["receiveOnlyChangedDeletes"], "changed": 0}
                return {"station": {"library_problem": deleted}}

        publisher = publish.Publisher(tmp, None, pcs, None)
        pairing = SimpleNamespace(library_id="p-library", server_device_id=ids)
        publish.POLL, publish.ALERT, publish.ASK, publish.STALL = 0.3, 1.5, 1, 90
        publisher._send(Api(), pairing)
        assert (ds / "2025" / "b.jpg").is_file() and publisher.status()["progress"] == 100
        print("OK publication : finie quand le serveur a tout")

        shutil.rmtree(ds / "2025")  # sur le NAS, hors de Syncthing
        srv.rescan("p-library")
        sender = threading.Thread(target=publisher._send, args=(Api(), pairing), daemon=True)
        sender.start()
        wait("alerte", lambda: publisher.status()["stuck"], 30)
        now = publisher.status()
        assert now["progress"] == 99.9 and now["stuck"]["waiting"] == 2, now
        assert now["stuck"]["names"] == ["2025", "2025/b.jpg"], now
        assert "2 éléments supprimés" in now["stuck"]["causes"][0], now
        assert sender.is_alive() and not (ds / "2025").exists(), "rien n'est annulé sans le propriétaire"
        print("OK publication : dossier supprimé sur le serveur, ce qui attend est nommé, rien n'est annulé")

        srv.call("POST", "/rest/db/revert?folder=p-library")  # « Annuler les modifications locales », par lui
        sender.join(60)
        assert not sender.is_alive() and (ds / "2025" / "b.jpg").is_file()
        assert publisher.status()["stuck"] is None and publisher.status()["progress"] == 100
        print("OK publication : changements annulés par le propriétaire, l'envoi finit seul")
    finally:
        publish.POLL, publish.ALERT, publish.ASK, publish.STALL = kept
        for st in (srv, pcs):
            st.stop()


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
        chain(tmp)
        atelier(tmp)
        publication(tmp)
    print("\nG3 Syncthing : OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
