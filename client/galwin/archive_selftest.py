"""Vérifie l'envoi de l'archive (homelab#507) contre un faux serveur qui suit le contrat de `archive_sync.py`.

    python client/galwin/archive_selftest.py

Dossiers temporaires uniquement. Contrôle : modes local / both / remote, envoi additif (jamais d'écrasement), reprise
après serveur injoignable, aucune suppression locale sans confirmation du serveur, noms accentués."""

from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from archive_sync import ArchiveSync, Remote
from common import utf8_console


class Fake:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.calls: list[str] = []
        self.expire_next = False  # la prochaine requête authentifiée répond 401 une fois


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
            if fake.expire_next:
                fake.expire_next = False
                self.body()
                self.reply(401)
                return False
            return True

        def do_POST(self):
            data = self.body()
            if self.path == "/api/auth/login":
                self.send_response(200)
                self.send_header("Set-Cookie", "s=1; Path=/")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
                return
            if self.path == "/api/archive/check":
                if fake.expire_next:
                    fake.expire_next = False
                    return self.reply(401)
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

        def sync(mode: str, url: str = base) -> ArchiveSync:
            return ArchiveSync(arch, state, mode, Remote(url, "proprietaire", "x"))

        put(arch, "2026-12-23 09h05/a.jpg", b"AAA")
        put(arch, "2026-12-23 09h05/a.json", b"{}")
        put(arch, "2026-12-23 09h05/scan été.dng", b"RAW" * 1000)

        r = ArchiveSync(arch, state, "local", None).sync_once()
        assert not r.uploaded and not fake.calls, "mode local : rien ne doit partir"
        print("OK local : aucun envoi")

        fake.expire_next = True  # session expirée au premier appel : reconnexion transparente
        r = sync("both").sync_once()
        assert len(r.uploaded) == 3 and not r.warnings, r
        assert set(fake.files) == {
            "2026-12-23 09h05/a.jpg",
            "2026-12-23 09h05/a.json",
            "2026-12-23 09h05/scan été.dng",
        }
        assert (arch / "2026-12-23 09h05" / "a.jpg").is_file(), "both : la copie du PC doit rester"
        print("OK both : 3 fichiers envoyés (accents compris), copie locale gardée, reconnexion sur 401")

        n = len(fake.calls)
        r = sync("both").sync_once()
        assert not r.uploaded and len(fake.calls) == n, "deuxième passe : rien à refaire"
        print("OK passe suivante sans renvoi")

        put(arch, "2026-12-23 09h05/a.jpg", b"AAA modifie")  # même nom, autre contenu que sur le serveur
        r = sync("both").sync_once()
        assert fake.files["2026-12-23 09h05/a.jpg"] == b"AAA", "jamais d'écrasement côté serveur"
        assert any("autre contenu" in w for w in r.warnings), r.warnings
        print("OK conflit : signalé, serveur intact, fichier local gardé")
        (arch / "2026-12-23 09h05" / "a.jpg").unlink()
        put(arch, "2026-12-23 09h05/a.jpg", b"AAA")  # retour au contenu d'origine

        put(arch, "lot2/b.jpg", b"BBB")
        down = sync("remote", "http://127.0.0.1:1")
        r = down.sync_once()
        assert r.pending and (arch / "lot2" / "b.jpg").is_file(), "serveur injoignable : rien n'est retiré"
        print("OK serveur injoignable : reprise différée, rien de supprimé")

        r = sync("remote").sync_once()
        assert not r.warnings, r.warnings
        assert fake.files["lot2/b.jpg"] == b"BBB"
        assert not any(arch.rglob("*.jpg")) and not any(arch.rglob("*.dng")), "remote : fichiers confirmés retirés"
        assert not (arch / "lot2").exists(), "dossier de lot vide retiré"
        print("OK remote : envoyé, confirmé, retiré du PC, dossiers vides nettoyés")

        c = put(arch, "lot3/c.jpg", b"CCC")
        s = sync("remote")
        s._upload(rep := type(r)())  # envoi sans libération
        c.write_bytes(b"CCC change apres envoi")
        s._release(rep)
        assert c.is_file(), "fichier modifié après l'envoi : jamais retiré"
        print("OK remote : un fichier modifié après l'envoi reste sur le PC")
    srv.shutdown()
    print("\nG3 archive : OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
