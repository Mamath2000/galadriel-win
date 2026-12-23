"""GalWin (homelab#506, jalon G2) : moteur Galadriel local et son interface dans une fenêtre, pour le propriétaire.

    python client/galwin/launcher.py [--home DOSSIER] [--library DOSSIER] [--browser | --publish]

- Réglages dans `<home>/config.json` (défaut `%LOCALAPPDATA%\\GalWin`) ; `--library` les met à jour.
- La bibliothèque est celle de `config.json` (variable `GALADRIEL_LIBRARY_GALWIN`, lue par `InstancePaths`), sinon
  `<home>/data/instances/galwin/library`. Aucune jonction.
- Connexion automatique : au premier lancement le compte du propriétaire est créé et son mot de passe temporaire est
  remplacé par un secret aléatoire, gardé chiffré (DPAPI) ; la fenêtre se connecte seule, y compris quand la session
  a expiré. Le serveur n'a aucun mode « sans mot de passe » : c'est le lanceur qui se connecte.
- Fermer la fenêtre, Ctrl-C ou SIGTERM arrête le moteur proprement.
- G3 (homelab#507) : une fois le PC appairé (`station.py pair`), le lanceur démarre Syncthing, qui partage l'atelier
  avec le serveur (`GALADRIEL_ATELIER_GALWIN` si `atelier` est réglé), relit l'appairage avec le jeton du poste, demande
  au serveur de transférer la boîte d'arrivée (`process_on_start`) et envoie l'archive selon `archive_mode`. Jeton
  illisible ou révoqué, serveur injoignable : GalWin démarre quand même, l'archive et le transfert attendent.
- G4 (homelab#508) : le dossier de la bibliothèque est partagé avec le serveur en envoi seul et en pause ; le bouton
  « Publier » de la fenêtre l'envoie (`publish.py`). `--publish` : publie sans fenêtre, puis s'arrête.
"""

from __future__ import annotations

import argparse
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

import station as station_mod
from archive_sync import build as build_archive_sync
from archive_sync import describe
from common import (
    POPEN_GROUP,
    SERVER,
    env_with_tools,
    find_exiftool,
    find_syncthing,
    free_port,
    rotate,
    static_dir,
    stop,
    utf8_console,
)
from config import INSTANCE, Config, clean_path, default_home
from credentials import load as load_secret
from credentials import save as save_secret
from link import Link
from publish import Publisher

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

    def get(self, path: str) -> dict:
        with self.opener.open(self.base + path, timeout=15) as r:
            return json.loads(r.read() or b"{}")


class LocalEngine:
    """Le moteur local vu du lanceur, avec sa propre session : une exécution du plan est-elle en cours ? (l'archive
    attend qu'elle finisse) ; préparation et fin d'une publication (homelab#508)."""

    def __init__(self, base: str, owner: str, password: str) -> None:
        self.api, self.owner, self.password = Api(base), owner, password
        self.logged = False
        self._lock = threading.Lock()

    def _call(self, fn):
        with self._lock:
            for _ in range(2):
                if not self.logged:
                    self.api.post("/api/auth/login", {"username": self.owner, "password": self.password})
                    self.logged = True
                try:
                    return fn()
                except urllib.error.HTTPError as e:
                    if e.code != 401:
                        raise
                    self.logged = False  # session expirée : reconnexion
        raise RuntimeError("connexion au moteur local refusée")

    def running(self) -> bool:
        return bool(self._call(lambda: self.api.get("/api/atelier/execute")).get("running"))

    def post(self, path: str) -> dict:
        return self._call(lambda: self.api.post(path, {}))


def reset_local_password(env: dict, owner: str) -> str:
    """Nouveau mot de passe temporaire du propriétaire **local** (console du moteur) : `owner.secret` perdu ou illisible
    (autre session Windows) se répare seul, sans rien demander. Ce compte n'existe que sur ce PC."""
    r = backend(["app.console", "reset-password", owner], env)
    found = re.search(r"^\s*Mot de passe\s*:\s*(\S+)", r.stdout, re.M)
    if r.returncode or not found:
        raise SystemExit("Compte local du propriétaire introuvable :\n" + (r.stderr or r.stdout)[-800:])
    return found.group(1)


def ensure_credentials(base: str, owner: str, secret_file: Path, temporary: str | None, env: dict) -> str:
    """Le mot de passe définitif du propriétaire local : relu, ou fabriqué en remplaçant un mot de passe temporaire
    (celui de la création de l'instance, sinon un nouveau, `reset_local_password`)."""
    stored = load_secret(secret_file)
    if stored:
        return stored
    api = Api(base)
    password = temporary or reset_local_password(env, owner)
    try:
        user = api.post("/api/auth/login", {"username": owner, "password": password})
        if user.get("must_change_password"):
            fresh = secrets.token_urlsafe(24)
            api.post("/api/account/password", {"current_password": password, "new_password": fresh})
            password = fresh
    except urllib.error.HTTPError as e:
        raise SystemExit(f"Connexion refusée pour le compte local « {owner} » (HTTP {e.code})") from None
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
    """Passes d'envoi de l'archive (homelab#507) tant que le lanceur tourne ; une erreur ne tue jamais la boucle. Un
    même avertissement n'est affiché qu'une fois de suite."""
    said: tuple = ()
    while not stop_event.is_set():
        try:
            rep = sync.sync_once()
            if rep.uploaded or rep.removed or (rep.warnings and tuple(rep.warnings) != said):
                print("archive :", describe(rep), *rep.warnings, sep="\n  ", flush=True)
            said = tuple(rep.warnings)
        except Exception as e:  # noqa: BLE001
            print(f"archive : passe interrompue ({e})", flush=True)
        stop_event.wait(every)


def start_station(home: Path, cfg: Config):
    """Syncthing du PC, s'il est appairé (`station.json`) : serveur et dossier atelier remis d'équerre. Rend le
    Syncthing lancé, ou None (pas appairé, binaire absent, échec : GalWin démarre quand même)."""
    pairing = station_mod.Pairing.load(home)
    if pairing is None:
        print("Synchro : PC non appairé (Paramètres › Serveur, dans la fenêtre)")
        return None
    if not find_syncthing():
        print("Synchro : Syncthing introuvable (python client/poc/fetch_tools.py), l'atelier n'est pas partagé")
        return None
    from syncthing import Syncthing, SyncthingError

    st = Syncthing(home)
    try:
        st.start()
        station_mod.configure(st, home, cfg, pairing)
    except (SyncthingError, OSError) as e:
        print(f"Synchro : Syncthing n'a pas démarré ({e})")
        st.stop()
        return None
    print(f"Synchro : atelier partagé avec le serveur ({station_mod.atelier_path(home, cfg)})")
    return st


def station_start(home: Path, cfg: Config, st, process: bool = True) -> None:
    """En tâche de fond, au lancement : appairage relu avec le jeton (ID du serveur, dossier), puis « traiter
    maintenant ». Rien de bloquant : un serveur injoignable ou un jeton révoqué est seulement signalé."""
    if not cfg.remote_url:
        return
    if station_mod.load_token(home) is None:
        print("Serveur : jeton du poste absent ou illisible, archive et transfert en attente (station.py pair)")
        return
    try:
        if st is not None:
            pairing = station_mod.refresh(home, cfg, st.my_id())
            if pairing is not None:
                station_mod.configure(st, home, cfg, pairing, pause_library=False)  # la pause vient du lancement
                if station_mod.forget_old_secret(home):  # appairage relu : l'ancien mot de passe gardé ne sert plus
                    print("Serveur : remote.secret, qui ne sert plus, est supprimé", flush=True)
        if process and cfg.process_on_start and (api := station_mod.station_api(home, cfg)) is not None:
            api.process()
            print("Serveur : transfert de la boîte d'arrivée vers l'atelier demandé", flush=True)
    except station_mod.Revoked as e:
        print(f"Serveur : {e}", flush=True)
    except (station_mod.Unreachable, station_mod.Refused) as e:
        print(f"Serveur : {e}", flush=True)
    except Exception as e:  # noqa: BLE001 - jamais d'arrêt de GalWin pour la synchro
        print(f"Serveur : erreur ({type(e).__name__}: {e})", flush=True)


def open_window(url: str, home: Path, cfg: Config, script: str, publisher: Publisher, link: Link) -> None:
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

        def process_inbox(self) -> dict:
            """Bouton « Traiter maintenant » de l'écran Lots (homelab#507)."""
            return station_mod.process_now(home, cfg)

        def publish(self) -> dict:
            """Bouton « Publier » (homelab#508) : la publication part en tâche de fond ; suivie par `publish_status`."""
            return publisher.start()

        def publish_status(self) -> dict:
            return publisher.status()

        def server_status(self) -> dict:
            """Paramètres › Serveur : ce PC est-il relié au serveur ?"""
            return link.status()

        def server_pair(self, url: str, user: str, password: str, replace: bool = False) -> dict:
            """Paramètres › Serveur : appairage par un bouton (le mot de passe n'est pas gardé)."""
            return link.pair(url, user, password, bool(replace))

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
    ap.add_argument("--publish", action="store_true", help="publie la bibliothèque vers le serveur, puis s'arrête")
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
    # Le moteur local est le seul éditeur de la bibliothèque (homelab#509) : le serveur, lui, est un visualiseur.
    extra = {
        "GALADRIEL_DATA": str(data),
        "GALADRIEL_STATIC": str(web),
        "GALADRIEL_COOKIE_SECURE": "false",
        "GALADRIEL_ROLE": "editor",
    }
    if library:
        extra["GALADRIEL_LIBRARY_" + INSTANCE.upper()] = str(library)
    if cfg.atelier_path():  # le dossier que Syncthing partage avec le serveur (homelab#507)
        extra["GALADRIEL_ATELIER_" + INSTANCE.upper()] = str(cfg.atelier_path())
    env = env_with_tools(extra)
    print(f"GalWin : {home}\nBibliothèque : {library or data / 'instances' / INSTANCE / 'library'}")
    print(f"exiftool : {find_exiftool() or 'ABSENT (python client/poc/fetch_tools.py)'}\n")
    temporary = ensure_instance(env, cfg.owner)
    print(f"Archive : {cfg.archive_mode}" + (f" ({cfg.remote_url})" if cfg.archive_mode != "local" else " (PC seul)"))
    done = threading.Event()

    port = cfg.port or free_port(18765)
    log = home / "galwin.log"
    rotate(log)
    url = f"http://127.0.0.1:{port}/"
    st = start_station(home, cfg)
    link: Link | None = None  # tient aussi le Syncthing lancé par un appairage fait dans la fenêtre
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
            password = ensure_credentials(url.rstrip("/"), cfg.owner, home / "owner.secret", temporary, env)
            script = login_script(cfg.owner, password)
            print(f"GalWin : {url}", flush=True)
            engine = LocalEngine(url.rstrip("/"), cfg.owner, password)
            publisher = Publisher(home, cfg, st, engine.post)
            link = Link(home, cfg, st, on_started=lambda started: setattr(publisher, "st", started))
            if a.publish:  # sans fenêtre : l'appairage relu, puis la publication
                station_start(home, cfg, st, process=False)
                answer = publisher.run()
                print(f"Publication : {answer['message']}", flush=True)
                return 0 if answer["ok"] else 1
            threading.Thread(target=station_start, args=(home, cfg, st), daemon=True).start()
            sync = build_archive_sync(home, cfg, data / "instances" / INSTANCE / "archive", busy=engine.running)
            if sync:
                threading.Thread(target=archive_loop, args=(sync, done), daemon=True).start()
            try:
                if a.headless:
                    while server.poll() is None:
                        time.sleep(0.5)
                else:
                    if a.browser:
                        raise ImportError
                    open_window(url, home, cfg, script, publisher, link)
            except ImportError:
                print("Fenêtre non disponible (pywebview) : navigateur, connexion manuelle. Ctrl-C pour arrêter.")
                webbrowser.open(url)
                while server.poll() is None:
                    time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            done.set()
            stop(server)
            if link is not None and link.st is not None and link.st is not st:
                link.st.stop()
            if st is not None:
                st.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
