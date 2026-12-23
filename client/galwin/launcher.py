"""GalWin (homelab#506, jalon G2) : moteur Galadriel local et son interface dans une fenêtre, pour le propriétaire.

    python client/galwin/launcher.py [--home DOSSIER] [--library DOSSIER] [--browser]

- Réglages dans `<home>/config.json` (défaut `%LOCALAPPDATA%\\GalWin`) ; `--library` les met à jour.
- La bibliothèque est celle de `config.json` (variable `GALADRIEL_LIBRARY_GALWIN`, lue par `InstancePaths`), sinon
  `<home>/data/instances/galwin/library`. Aucune jonction.
- Connexion automatique : au premier lancement le compte du propriétaire est créé et son mot de passe temporaire est
  remplacé par un secret aléatoire, gardé chiffré (DPAPI) ; la fenêtre se connecte seule, y compris quand la session
  a expiré. Le serveur n'a aucun mode « sans mot de passe » : c'est le lanceur qui se connecte.
- Fermer la fenêtre, Ctrl-C ou SIGTERM arrête le moteur proprement.
"""

from __future__ import annotations

import argparse
import getpass
import http.cookiejar
import json
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from archive_sync import build as build_archive_sync
from archive_sync import describe
from common import POPEN_GROUP, SERVER, env_with_tools, find_exiftool, free_port, static_dir, stop, utf8_console
from config import INSTANCE, Config, clean_path, default_home
from credentials import load as load_secret
from credentials import save as save_secret

# --- moteur ----------------------------------------------------------------------------------------------------------


def backend(args: list[str], env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", *args],
        cwd=SERVER,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def ensure_instance(env: dict, owner: str) -> str | None:
    """Crée l'instance et son propriétaire si besoin ; renvoie le mot de passe temporaire à la création."""
    listing = backend(["app.console", "list"], env)
    if listing.returncode:
        raise SystemExit("Impossible de lire les instances :\n" + (listing.stderr or listing.stdout)[-800:])
    if re.search(rf"^{INSTANCE}\t", listing.stdout, re.M):
        return None
    r = backend(["app.console", "create-instance", INSTANCE, "--owner", owner, "--name", "GalWin"], env)
    if r.returncode:
        raise SystemExit("Création de l'instance impossible :\n" + (r.stderr or r.stdout)[-800:])
    found = re.search(r"^\s*Mot de passe\s*:\s*(\S+)", r.stdout, re.M)
    if not found:
        raise SystemExit("Mot de passe temporaire introuvable dans la sortie de la console :\n" + r.stdout[-800:])
    return found.group(1)


# --- compte ----------------------------------------------------------------------------------------------------------


class Api:
    """Appels JSON au moteur local, avec leur jar de cookies (la session n'est pas celle de la fenêtre)."""

    def __init__(self, base: str) -> None:
        self.base = base
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def post(self, path: str, body: dict) -> dict:
        req = urllib.request.Request(
            self.base + path,
            json.dumps(body).encode("utf-8"),
            {"Content-Type": "application/json"},
        )
        with self.opener.open(req, timeout=15) as r:
            return json.loads(r.read() or b"{}")


def ensure_credentials(base: str, owner: str, secret_file: Path, temporary: str | None) -> str:
    """Le mot de passe définitif du propriétaire : relu, ou fabriqué en remplaçant le mot de passe temporaire."""
    stored = load_secret(secret_file)
    if stored:
        return stored
    api = Api(base)
    password = temporary or getpass.getpass(f"Mot de passe actuel du compte « {owner} » (gardé chiffré) : ")
    try:
        user = api.post("/api/auth/login", {"username": owner, "password": password})
        if user.get("must_change_password"):
            fresh = secrets.token_urlsafe(24)
            api.post("/api/account/password", {"current_password": password, "new_password": fresh})
            password = fresh
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Connexion refusée pour « {owner} » (HTTP {e.code}) : mot de passe incorrect ?") from None
    save_secret(secret_file, password)
    return password


def login_script(owner: str, password: str) -> str:
    """Exécuté par la fenêtre une fois la page chargée : se connecte (cookie HttpOnly posé par le moteur), recharge.
    Sans effet si la session est encore valable."""
    creds = json.dumps({"username": owner, "password": password})
    return (
        "(async()=>{"
        "const s=await (await fetch('/api/auth/status')).json();"
        "if(s.authenticated)return;"
        "const r=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},"
        f"body:{json.dumps(creds)}}});"
        "if(r.ok)location.reload();"
        "})()"
    )


# --- lancement -------------------------------------------------------------------------------------------------------


def wait_ready(server: subprocess.Popen, url: str, log: Path) -> None:
    for _ in range(120):
        if server.poll() is not None:
            raise SystemExit(f"Le moteur s'est arrêté (voir {log})")
        try:
            urllib.request.urlopen(url + "api/health", timeout=2)
            return
        except OSError:
            time.sleep(0.5)
    raise SystemExit("Le moteur ne répond pas")


def archive_loop(sync, stop_event: threading.Event, every: float = 60) -> None:
    """Passes d'envoi de l'archive (homelab#507) tant que le lanceur tourne ; une erreur ne tue jamais la boucle."""
    while not stop_event.is_set():
        try:
            rep = sync.sync_once()
            if rep.uploaded or rep.removed or rep.warnings:
                print("archive :", describe(rep), *rep.warnings, sep="\n  ", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"archive : passe interrompue ({e})", flush=True)
        stop_event.wait(every)


def open_window(url: str, home: Path, script: str) -> None:
    import webview  # ImportError : l'appelant retombe sur le navigateur

    class Bridge:
        """Exposé à la page comme `window.pywebview.api` (voir frontend/src/library/hostWindow.ts)."""

        def __init__(self) -> None:
            self.full = False

        def set_fullscreen(self, on: bool) -> bool:
            if bool(on) != self.full:
                win.toggle_fullscreen()
                self.full = bool(on)
            return self.full

    win = webview.create_window("GalWin", url, width=1500, height=950, js_api=Bridge())

    def on_loaded() -> None:  # pywebview exige un retour hachable : ne rien renvoyer
        win.evaluate_js(script)

    win.events.loaded += on_loaded
    webview.start(storage_path=str(home / "webview"), private_mode=False)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--home", type=Path, default=default_home(), help="dossier de GalWin (défaut : %%LOCALAPPDATA%%\\GalWin)"
    )
    ap.add_argument("--library", help="dossier de la bibliothèque : enregistré dans config.json")
    ap.add_argument("--browser", action="store_true", help="navigateur par défaut au lieu de la fenêtre WebView2")
    ap.add_argument("--headless", action="store_true", help="ni fenêtre ni navigateur (smoke.py) : attend Ctrl-C")
    a = ap.parse_args()
    utf8_console()
    # `finally` arrête alors le moteur (Ctrl+Break : c'est ainsi que `stop()` demande l'arrêt sous Windows)
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: sys.exit(0))
    home = a.home.resolve()
    cfg = Config.load(home)
    if a.library:
        cfg.library = str(clean_path(a.library).resolve())
        cfg.save(home)
    library = cfg.library_path()
    if library:
        try:
            library.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise SystemExit(f"Dossier de bibliothèque inutilisable ({library}) : {e}") from None
    web = static_dir()
    if not web:
        raise SystemExit("Interface construite introuvable : lancer `npm run build` dans frontend/.")

    data = home / "data"
    data.mkdir(parents=True, exist_ok=True)
    extra = {"GALADRIEL_DATA": str(data), "GALADRIEL_STATIC": str(web), "GALADRIEL_COOKIE_SECURE": "false"}
    if library:
        extra["GALADRIEL_LIBRARY_" + INSTANCE.upper()] = str(library)
    env = env_with_tools(extra)
    print(f"GalWin : {home}\nBibliothèque : {library or data / 'instances' / INSTANCE / 'library'}")
    print(f"exiftool : {find_exiftool() or 'ABSENT (python client/poc/fetch_tools.py)'}\n")
    temporary = ensure_instance(env, cfg.owner)
    sync = build_archive_sync(home, cfg, data / "instances" / INSTANCE / "archive")
    print(f"Archive : {cfg.archive_mode}" + (f" ({cfg.remote_url})" if sync else " (PC seul)"))
    done = threading.Event()

    port = cfg.port or free_port(18765)
    log = home / "galwin.log"
    url = f"http://127.0.0.1:{port}/"
    with log.open("ab") as logf:
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory", "--host", "127.0.0.1"]
            + ["--port", str(port), "--log-level", "info"],
            cwd=SERVER,
            env=env,
            stdout=logf,
            stderr=subprocess.STDOUT,
            creationflags=POPEN_GROUP,
        )
        try:
            wait_ready(server, url, log)
            password = ensure_credentials(url.rstrip("/"), cfg.owner, home / "owner.secret", temporary)
            script = login_script(cfg.owner, password)
            print(f"GalWin : {url}", flush=True)
            if sync:
                threading.Thread(target=archive_loop, args=(sync, done), daemon=True).start()
            try:
                if a.headless:
                    while server.poll() is None:
                        time.sleep(0.5)
                else:
                    if a.browser:
                        raise ImportError
                    open_window(url, home, script)
            except ImportError:
                print(
                    "Fenêtre non disponible (pywebview) : navigateur, connexion manuelle. Ctrl-C pour arrêter."
                )
                webbrowser.open(url)
                while server.poll() is None:
                    time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            done.set()
            stop(server)
    return 0


if __name__ == "__main__":
    sys.exit(main())
