"""Essai de la mise à jour (homelab#511) contre un faux GitHub local : rien n'est lancé ni installé.

python client/galwin/update_selftest.py"""

from __future__ import annotations

import hashlib
import http.server
import json
import tempfile
import threading
from pathlib import Path

from update import Updater

SETUP = b"MZ" + bytes(range(256)) * 4000


def main() -> int:
    release: dict = {}
    code = [200]

    class GitHub(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps(release).encode() if self.path == "/latest" else SETUP
            self.send_response(code[0] if self.path == "/latest" else 200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a) -> None:
            pass

    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GitHub)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{web.server_port}"

    def publish(version: str, digest: str | None = None, host: str = base, **more) -> None:
        asset = {
            "name": f"GalWin-Setup-{version}.exe",
            "browser_download_url": f"{host}/dl/v{version}/GalWin-Setup-{version}.exe",
            "digest": digest or "sha256:" + hashlib.sha256(SETUP).hexdigest(),
            "size": len(SETUP),
        }
        release.clear()
        release.update({"tag_name": f"v{version}", "html_url": f"{base}/v{version}", "assets": [asset], **more})

    with tempfile.TemporaryDirectory(prefix="galwin-update-") as tmp:
        busy = [False]
        up = Updater(Path(tmp), "0.9.10", lambda: busy[0], api=f"{base}/latest", downloads=f"{base}/dl/")

        def install() -> dict:
            closed = threading.Event()
            up.installer = None
            up.start(closed.set)
            for t in threading.enumerate():
                if t.name == "installation":
                    t.join(20)
            assert closed.is_set() == (up.installer is not None)
            return up.status()

        for version, more in (
            ("0.9.10", {}),
            ("0.9.9", {}),
            ("0.10.0", {"prerelease": True}),
            ("0.10.0", {"assets": []}),
        ):
            publish(version, **more)
            assert not up.check() and up.status()["latest"] is None, (version, more)
        publish("0.10.0", digest="sha1:abc")
        assert not up.check(), "sans empreinte SHA-256 : pas proposée"
        publish("0.10.0", host="http://ailleurs.example")
        assert not up.check(), "fichier d'un autre site : pas proposé"
        assert install()["running"] is False and up.installer is None, "rien à installer"
        print("OK version égale, plus ancienne, préversion, sans installeur sûr : rien de proposé")

        def ask() -> tuple[bool, str, str | None]:
            r = up.check_now()
            return r["ok"], r["answer"], r["state"]["latest"]

        publish("0.9.10")
        assert ask() == (True, "GalWin est à jour.", None)
        publish("0.10.0", assets=[])
        ok, answer, latest = ask()
        assert ok and latest is None and "0.10.0" in answer and "pas encore prêt" in answer, answer
        publish("0.10.0")
        assert ask() == (True, "", "0.10.0")
        for status, text in ((403, "limite"), (429, "limite"), (500, "500")):
            code[0] = status
            ok, answer, latest = ask()
            assert not ok and text in answer and latest == "0.10.0", (status, answer)
        code[0] = 200
        api, up.api = up.api, "http://127.0.0.1:1/latest"
        ok, answer, _ = ask()
        assert not ok and "ne répond pas" in answer, answer
        up.api = api
        up._set(running=True)
        publish("0.11.0")
        up.check()
        assert ask() == (True, "", "0.10.0"), "version changée sous un téléchargement"
        up._set(running=False)
        print("OK recherche à la demande : à jour, disponible, installeur absent, limite de GitHub, hors ligne")

        publish("0.10.0")
        assert up.check() and up.status()["latest"] == "0.10.0"
        busy[0] = True
        state = install()
        assert up.installer is None and "en cours" in state["message"], state
        busy[0] = False
        print("OK export ou publication en cours : mise à jour refusée")

        publish("0.10.0", digest="sha256:" + "0" * 64)
        up.check()
        state = install()
        assert up.installer is None and "supprimé" in state["message"], state
        assert not list((Path(tmp) / "updates").iterdir()), "fichier douteux gardé"
        print("OK empreinte fausse : fichier supprimé, rien de lancé")

        publish("0.10.0")
        up.check()
        state = install()
        assert up.installer and up.installer.read_bytes() == SETUP and state["progress"] == 100, state
        print("OK installeur téléchargé et vérifié, fenêtre fermée ensuite")
    web.shutdown()
    print("\nMise à jour : OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
