"""Lanceur du POC GalWin (homelab#505) : le backend Galadriel et son interface dans une fenêtre, sur ce PC.

    python client/poc/galwin_poc.py [--data DOSSIER] [--owner NOM] [--port N] [--library DOSSIER]
                                    [--syncthing] [--browser]

Au premier lancement, crée une instance « galwin » et son propriétaire : le mot de passe temporaire s'affiche
une seule fois dans cette console. Ensuite démarre le serveur sur 127.0.0.1, et ouvre une fenêtre (WebView2 via
pywebview ; le navigateur par défaut avec --browser ou si pywebview manque). Fermer la fenêtre arrête tout.
Les photos se déposent dans <data>/instances/galwin/inbox (à trier dans l'interface) ou, déjà classées, dans
<data>/instances/galwin/library/<année>/<AAAA-MM-JJ - Nom>/ puis « Analyser » (ou `python -m app.library scan`).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
import urllib.request
import uuid
import webbrowser
from pathlib import Path

from common import (
    IS_WIN,
    POPEN_GROUP,
    SERVER,
    default_data,
    env_with_tools,
    find_exiftool,
    find_syncthing,
    free_port,
    static_dir,
    stop,
    utf8_console,
)

INSTANCE = "galwin"


def backend(args: list[str], env: dict, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", *args],
        cwd=SERVER,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        **kw,
    )


def ensure_instance(env: dict, owner: str) -> None:
    listing = backend(["app.console", "list"], env)
    if listing.returncode:
        raise SystemExit("Impossible de lire les instances :\n" + (listing.stderr or listing.stdout)[-800:])
    if re.search(rf"^{INSTANCE}\t", listing.stdout, re.M):
        return
    r = backend(["app.console", "create-instance", INSTANCE, "--owner", owner, "--name", "GalWin"], env)
    if r.returncode:
        raise SystemExit("Création de l'instance impossible :\n" + (r.stderr or r.stdout)[-800:])
    print(r.stdout)  # la bannière porte le mot de passe temporaire, affiché une seule fois


def link_library(data: Path, target: Path) -> None:
    """Make `instances/<id>/library` point at `target` (an existing folder, ideally on a local NTFS disk).

    The instance layout is fixed (`InstancePaths.under`), so the library is redirected with a directory junction
    (`mklink /J`, no admin rights needed) or a symlink elsewhere. Done once, while the library is still empty.
    Keep `target` on the same volume as the data folder if you can: imports use hard links, which cannot cross
    volumes (the code falls back to copy + delete, slower)."""
    # `"W:\Nos Photos\"` in PowerShell reaches us as `W:\Nos Photos"` (the backslash escapes the quote): clean it up.
    target = Path(str(target).strip().strip('"').rstrip("\\")).resolve()
    try:
        target.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise SystemExit(f"Dossier de bibliothèque inutilisable ({target}) : {e}") from None
    lib = data / "instances" / INSTANCE / "library"
    if lib.resolve() == target:
        return
    if lib.is_symlink() or (lib.is_dir() and not any(lib.iterdir())):
        os.rmdir(lib)  # removes an empty folder or a junction; a symlink to a folder too on Windows
    else:
        raise SystemExit(f"{lib} contient déjà des fichiers : déplacez-les vers {target} puis relancez.")
    lib.parent.mkdir(parents=True, exist_ok=True)
    if IS_WIN:
        # A junction only reaches local volumes; a mapped network drive (W:) needs a symbolic link, which Windows
        # allows without admin rights once Developer Mode is on (Settings > System > For developers).
        r = subprocess.run(["cmd", "/c", "mklink", "/J", str(lib), str(target)], capture_output=True, text=True)
        if r.returncode:
            try:
                lib.symlink_to(target, target_is_directory=True)
            except OSError as e:
                lib.mkdir(exist_ok=True)  # leave the instance usable, with its empty library
                raise SystemExit(
                    f"Lien vers {target} impossible.\n  jonction : {(r.stdout + r.stderr).strip()}\n"
                    f"  lien symbolique : {e}\n"
                    "Active le mode développeur (Paramètres > Système > Espace développeurs) puis relance."
                ) from None
    else:
        lib.symlink_to(target, target_is_directory=True)
    print(f"Bibliothèque : {target}")


def start_syncthing(data: Path) -> subprocess.Popen | None:
    st = find_syncthing()
    if not st:
        print("Syncthing absent (python client/poc/fetch_tools.py) : lancé sans synchronisation.")
        return None
    home = data.parent / "syncthing"
    home.mkdir(parents=True, exist_ok=True)
    keyfile = home / "api-key.txt"
    key = keyfile.read_text().strip() if keyfile.exists() else uuid.uuid4().hex
    keyfile.write_text(key)
    port = free_port(18384)
    env = env_with_tools({"STGUIAPIKEY": key, "STNOUPGRADE": "1"})
    p = subprocess.Popen(
        [st, "serve", "--home", str(home), "--no-browser", "--gui-address", f"127.0.0.1:{port}"],
        env=env,
        stdout=(home / "syncthing.log").open("ab"),
        stderr=subprocess.STDOUT,
        creationflags=POPEN_GROUP,
    )
    for _ in range(60):
        try:
            rq = urllib.request.Request(f"http://127.0.0.1:{port}/rest/system/status", headers={"X-API-Key": key})
            print("Syncthing prêt, appareil", json.load(urllib.request.urlopen(rq, timeout=2))["myID"])
            return p
        except OSError:
            time.sleep(0.5)
    print("Syncthing ne répond pas (voir", home / "syncthing.log", ")")
    return p


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, default=default_data())
    ap.add_argument("--owner", default="proprietaire")
    ap.add_argument(
        "--port", type=int, default=0, help="port local du serveur (défaut : un port libre à partir de 18765)"
    )
    ap.add_argument("--library", type=Path, help="dossier existant de la bibliothèque (défaut : sous --data)")
    ap.add_argument("--syncthing", action="store_true", help="démarre aussi Syncthing (tools/syncthing)")
    ap.add_argument("--browser", action="store_true", help="navigateur par défaut au lieu de la fenêtre WebView2")
    a = ap.parse_args()
    utf8_console()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # `finally` arrête alors serveur et Syncthing
    data = a.data.resolve()
    data.mkdir(parents=True, exist_ok=True)
    web = static_dir()
    if not web:
        raise SystemExit("Interface construite introuvable (frontend/dist ou frontend-dist).")
    env = env_with_tools(
        {"GALADRIEL_DATA": str(data), "GALADRIEL_STATIC": str(web), "GALADRIEL_COOKIE_SECURE": "false"}
    )
    print(f"Données : {data}\nexiftool : {find_exiftool() or 'ABSENT (python client/poc/fetch_tools.py)'}\n")
    ensure_instance(env, a.owner)
    if a.library:
        link_library(data, a.library)

    port = a.port or free_port(18765)
    log = (data.parent / "galwin.log").open("ab")
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "info",
        ],
        cwd=SERVER,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        creationflags=POPEN_GROUP,
    )
    st = start_syncthing(data) if a.syncthing else None
    url = f"http://127.0.0.1:{port}/"
    try:
        for _ in range(120):
            if server.poll() is not None:
                raise SystemExit(f"Le serveur s'est arrêté (voir {log.name})")
            try:
                urllib.request.urlopen(url + "api/health", timeout=2)
                break
            except OSError:
                time.sleep(0.5)
        else:
            raise SystemExit("Le serveur ne répond pas")
        print(f"GalWin : {url}  (instance « {INSTANCE} »)")
        try:
            if a.browser:
                raise ImportError
            import webview

            class Bridge:
                """Exposed to the page as `window.pywebview.api` (see frontend/src/library/hostWindow.ts)."""

                def __init__(self) -> None:
                    self.full = False

                def set_fullscreen(self, on: bool) -> bool:
                    if bool(on) != self.full:
                        win.toggle_fullscreen()
                        self.full = bool(on)
                    return self.full

            win = webview.create_window("GalWin", url, width=1500, height=950, js_api=Bridge())
            webview.start(storage_path=str(data.parent / "webview"), private_mode=False)  # le cookie de session survit
        except ImportError:
            print("Fenêtre non disponible (pywebview) : navigateur par défaut. Ctrl-C pour arrêter.")
            webbrowser.open(url)
            while server.poll() is None:
                time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        for p in (st, server):
            if p and p.poll() is None:
                stop(p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
