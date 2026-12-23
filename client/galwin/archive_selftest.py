"""Vérifie l'envoi de l'archive (homelab#507) contre un faux serveur qui suit le contrat de `archive_sync.py`.

    python client/galwin/archive_selftest.py

Dossiers temporaires uniquement. Contrôle : modes local / both / remote, envoi additif (jamais d'écrasement), reprise
après serveur injoignable, aucune suppression locale sans confirmation du serveur, noms accentués, jeton du poste
(absent ou révoqué : l'archive attend), pas de passe pendant une exécution du plan, fichiers récents laissés."""

from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from archive_sync import ArchiveSync, Remote
from common import utf8_console
from station import StationApi

TOKEN = "galwin.galwin.secret-de-test"
LOT = "2026-12 - proprietaire - Scans/2026-12-23 09h05m07"  # un lot, une exécution


class Fake:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.calls: list[str] = []
        self.revoked = False  # le poste a été retiré : son jeton ne vaut plus rien


def handler(fake: Fake):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):  # silence
            pass

        def reply(self, code: int, body: dict | None = None) -> None:
            raw = json.dumps(body or {}).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def body(self) -> bytes:
            return self.rfile.read(int(self.headers.get("Content-Length", 0)))

        def authed(self) -> bool:
            """Le jeton du poste, et lui seul (pas de cookie, pas de mot de passe)."""
            if fake.revoked or self.headers.get("Authorization") != f"Bearer {TOKEN}" or self.headers.get("Cookie"):
                self.reply(401)
                return False
            return True

        def do_POST(self):
            data = self.body()
            if not self.authed():
                return
            if self.path == "/api/archive/check":
                missing, conflict = [], []
                for f in json.loads(data)["files"]:
                    have = fake.files.get(f["path"])
                    if have is None:
                        missing.append(f["path"])
                    elif hashlib.sha256(have).hexdigest() != f["sha256"]:
                        conflict.append(f["path"])
                fake.calls.append("check")
                return self.reply(200, {"missing": missing, "conflict": conflict})
            self.reply(404)

        def do_PUT(self):
            data = self.body()
            if not self.authed():
                return
            rel = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)["path"][0]
            if hashlib.sha256(data).hexdigest() != self.headers["X-Sha256"]:
                return self.reply(422)
            have = fake.files.get(rel)
            if have is None:
                fake.files[rel] = data
                fake.calls.append("put " + rel)
                return self.reply(201)
            self.reply(200 if have == data else 409)

    return H


def put(root: Path, rel: str, data: bytes) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def main() -> int:
    utf8_console()
    fake = Fake()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler(fake))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    with tempfile.TemporaryDirectory(prefix="galwin-archive-") as tmp:
        tmp = Path(tmp)
        arch, state = tmp / "archive", tmp / "state.json"

        def sync(mode: str, url: str = base, **more) -> ArchiveSync:
            remote = Remote(StationApi(url, TOKEN))
            return ArchiveSync(arch, state, mode, remote, clock=more.pop("clock", lambda: time.time() + 60), **more)

        put(arch, f"{LOT}/a.jpg", b"AAA")
        put(arch, f"{LOT}/a.json", b"{}")
        put(arch, f"{LOT}/scan été.dng", b"RAW" * 1000)

        r = ArchiveSync(arch, state, "local", None).sync_once()
        assert not r.uploaded and not fake.calls, "mode local : rien ne doit partir"
        print("OK local : aucun envoi")

        r = ArchiveSync(arch, state, "both", lambda: None).sync_once()
        assert r.pending and not fake.calls and "jeton" in r.warnings[0], r
        print("OK jeton absent ou illisible : l'archive attend, rien ne part")

        r = sync("both", clock=time.time).sync_once()
        assert not r.uploaded and not fake.calls, "fichiers de moins de 30 s : laissés au moteur"
        print("OK fichiers tout juste archivés par le moteur : pas encore lus")

        r = sync("both", busy=lambda: True).sync_once()
        assert r.pending and not fake.calls, "exécution du plan en cours : pas de passe"
        print("OK pas de passe pendant une exécution du plan")

        r = sync("both").sync_once()
        assert len(r.uploaded) == 3 and not r.warnings, r
        assert set(fake.files) == {f"{LOT}/a.jpg", f"{LOT}/a.json", f"{LOT}/scan été.dng"}
        assert (arch / LOT / "a.jpg").is_file(), "both : la copie du PC doit rester"
        print("OK both : 3 fichiers envoyés avec le jeton du poste (accents compris), copie locale gardée")

        n = len(fake.calls)
        r = sync("both").sync_once()
        assert not r.uploaded and len(fake.calls) == n, "deuxième passe : rien à refaire"
        print("OK passe suivante sans renvoi")

        put(arch, f"{LOT}/a.jpg", b"AAA modifie")  # même nom, autre contenu que sur le serveur
        r = sync("both").sync_once()
        assert fake.files[f"{LOT}/a.jpg"] == b"AAA", "jamais d'écrasement côté serveur"
        assert any("autre contenu" in w for w in r.warnings), r.warnings
        print("OK conflit : signalé, serveur intact, fichier local gardé")
        (arch / LOT / "a.jpg").unlink()
        put(arch, f"{LOT}/a.jpg", b"AAA")  # retour au contenu d'origine

        put(arch, "lot2/2026-12-24 10h00m00/b.jpg", b"BBB")
        down = sync("remote", "http://127.0.0.1:1")
        r = down.sync_once()
        assert r.pending and (arch / "lot2" / "2026-12-24 10h00m00" / "b.jpg").is_file(), "injoignable : rien retiré"
        print("OK serveur injoignable : reprise différée, rien de supprimé")

        fake.revoked = True
        r = sync("remote").sync_once()
        assert r.pending and any("appairage" in w for w in r.warnings), r.warnings
        assert (arch / "lot2" / "2026-12-24 10h00m00" / "b.jpg").is_file(), "jeton révoqué : rien n'est retiré"
        print("OK jeton révoqué : la passe s'arrête, rien de supprimé du PC")
        fake.revoked = False

        r = sync("remote").sync_once()
        assert not r.warnings, r.warnings
        assert fake.files["lot2/2026-12-24 10h00m00/b.jpg"] == b"BBB"
        assert not any(arch.rglob("*.jpg")) and not any(arch.rglob("*.dng")), "remote : fichiers confirmés retirés"
        assert not (arch / "lot2").exists(), "dossier de lot vide retiré"
        print("OK remote : envoyé, confirmé, retiré du PC, dossiers vides nettoyés")

        fresh = arch / "lot4" / "2026-12-24 11h00m00"
        fresh.mkdir(parents=True)  # le moteur vient de créer le dossier de son exécution
        sync("remote", clock=time.time).sync_once()
        assert fresh.is_dir(), "un dossier tout juste créé par le moteur n'est pas retiré"
        print("OK remote : le dossier d'une exécution qui commence reste en place")

        c = put(arch, "lot3/c.jpg", b"CCC")
        s = sync("remote")
        s.remote = s._remote
        s._upload(rep := type(r)())  # envoi sans libération
        c.write_bytes(b"CCC change apres envoi")
        s.clock = lambda: time.time() + 120
        s._release(rep)
        assert c.is_file(), "fichier modifié après l'envoi : jamais retiré"
        print("OK remote : un fichier modifié après l'envoi reste sur le PC")
    srv.shutdown()
    print("\nG3 archive : OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
