"""GalWin (homelab#506, jalon G2) : moteur Galadriel local et son interface dans une fenêtre, pour le propriétaire.

    python client/galwin/launcher.py [--home DOSSIER] [--library DOSSIER] [--browser | --publish]

- Réglages dans `<home>/config.json` (défaut : voir `config.py`) ; `--library` les met à jour.
- La bibliothèque est celle de `config.json` (variable `GALADRIEL_LIBRARY_GALWIN`, lue par `InstancePaths`), sinon
  `<home>/data/instances/galwin/library`. Aucune jonction.
- Premier lancement : la fenêtre montre l'écran d'installation (`firstrun.py`) ; le moteur tourne sans instance tant
  que les dossiers ne sont pas choisis, puis il est relancé avec eux. `--library` (scripts, smoke) installe sans
  écran, avec les dossiers par défaut sous `<home>/data`.
- Connexion invisible : le compte du propriétaire local est créé avec l'instance, son mot de passe temporaire est
  remplacé par un secret aléatoire, gardé chiffré (DPAPI). La page le demande au pont (`sign_in`) quand elle n'a pas
  de session : aucun écran de connexion, aucune déconnexion. Le serveur n'a aucun mode « sans mot de passe ».
- Fermer la fenêtre, Ctrl-C ou SIGTERM arrête le moteur proprement.
- G3 (homelab#507) : une fois le PC appairé (`station.py pair`), le lanceur démarre Syncthing, qui partage l'atelier
  avec le serveur (`GALADRIEL_ATELIER_GALWIN` si `atelier` est réglé), relit l'appairage avec le jeton du poste et
  envoie l'archive selon `archive_mode`. Les photos en attente sur le serveur sont seulement annoncées (étape Lots) :
  leur transfert suit son délai ou « Traiter maintenant » (homelab#514). Jeton illisible ou révoqué, serveur
  injoignable : GalWin démarre quand même, l'archive et le transfert attendent.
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
import traceback
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable
from pathlib import Path

import firstrun
import station as station_mod
import windowed
from archive_sync import ArchiveSync, describe
from archive_sync import build as build_archive_sync
from common import (
    NO_WINDOW,
    PACKAGED,
    POPEN_GROUP,
    PYTHON,
    ROOT,
    SERVER,
    env_with_tools,
    find_exiftool,
    find_syncthing,
    free_port,
    rotate,
    static_dir,
    stop,
    utf8_console,
    version,
)
from config import INSTANCE, Config, clean_path, default_home
from credentials import load as load_secret
from credentials import save as save_secret
from folders import Folders
from link import Link
from publish import Publisher
from update import Updater

# --- moteur ----------------------------------------------------------------------------------------------------------


def backend(args: list[str], env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [PYTHON, "-m", *args],
        cwd=SERVER,
        creationflags=NO_WINDOW,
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

    def __init__(self, base: str, owner: str, password) -> None:
        """`password()` : le secret du propriétaire local, None tant que l'installation n'a pas créé l'instance."""
        self.api, self.owner, self.password = Api(base), owner, password
        self.logged = False
        self._lock = threading.Lock()

    def _call(self, fn):
        with self._lock:
            for _ in range(2):
                if not self.logged:
                    if not (password := self.password()):
                        raise RuntimeError("GalWin n'est pas encore installé")
                    self.api.post("/api/auth/login", {"username": self.owner, "password": password})
                    self.logged = True
                try:
                    return fn()
                except urllib.error.HTTPError as e:
                    if e.code != 401:
                        raise
                    self.logged = False  # session expirée : reconnexion
        raise RuntimeError("connexion au moteur local refusée")

    def running(self) -> bool:
        return bool(self.get("/api/atelier/execute").get("running"))

    def get(self, path: str) -> dict:
        return self._call(lambda: self.api.get(path))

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


def station_start(home: Path, cfg: Config, st) -> None:
    """En tâche de fond, au lancement : appairage relu avec le jeton (ID du serveur, dossier). Rien de
    bloquant : un serveur injoignable ou un jeton révoqué est seulement signalé."""
    if not cfg.remote_url or station_mod.Pairing.load(home) is None:
        return
    if station_mod.load_token(home) is None:
        print("Serveur : jeton du poste absent ou illisible, archive et transfert en attente (station.py pair)")
        return
    try:
        if st is not None:
            pairing = station_mod.refresh(home, cfg, st.my_id())
            with station_mod.STATE_LOCK:  # le PC a pu être délié pendant la demande : Syncthing ne reprend rien
                if pairing is None or station_mod.Pairing.load(home) is None:
                    return
                station_mod.configure(st, home, cfg, pairing, pause_library=False)  # la pause vient du lancement
                if station_mod.forget_old_secret(home):  # appairage relu : l'ancien mot de passe gardé ne sert plus
                    print("Serveur : remote.secret, qui ne sert plus, est supprimé", flush=True)
    except station_mod.Revoked as e:
        print(f"Serveur : {e}", flush=True)
    except (station_mod.Unreachable, station_mod.Refused) as e:
        print(f"Serveur : {e}", flush=True)
    except Exception as e:  # noqa: BLE001 - jamais d'arrêt de GalWin pour la synchro
        print(f"Serveur : erreur ({type(e).__name__}: {e})", flush=True)


# Marque de la fenêtre de GalWin dans l'agent utilisateur : la page sait dès son premier rendu qu'elle est dans GalWin
# (le pont `window.pywebview.api` n'arrive qu'après), voir frontend/src/library/hostWindow.ts.
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/140.0.0.0 Safari/537.36 GalWin/1"
)


class Engine:
    """Le moteur local (uvicorn), sur un port fixe pour toute la session : relancé quand l'installation a choisi les
    dossiers, ou quand ils changent (`folders.py`). Tant qu'ils ne sont pas choisis, il tourne sans instance (l'écran
    d'installation seul)."""

    def __init__(self, home: Path, cfg: Config, web: Path, port: int) -> None:
        self.home, self.cfg, self.web = home, cfg, web
        self.data = home / "data"
        self.url = f"http://127.0.0.1:{port}/"
        # adresse de la fenêtre : la version en fait une nouvelle page après une mise à jour, sinon WebView2 peut garder
        # l'ancienne en cache, qui ne sait pas répondre au nouveau GalWin (homelab#419)
        self.page = f"{self.url}?v={version()}"
        self.port = port
        self.log = home / "galwin.log"
        self.proc: subprocess.Popen | None = None
        self.password: str | None = None
        self._logf = None
        self.lock = threading.Lock()

    @property
    def installed(self) -> bool:
        return self.cfg.folders_chosen

    def env(self) -> dict:
        # Le moteur local est le seul éditeur de la bibliothèque (homelab#509) : le serveur, lui, est un visualiseur.
        extra = {
            "GALADRIEL_DATA": str(self.data),
            "GALADRIEL_STATIC": str(self.web),
            "GALADRIEL_COOKIE_SECURE": "false",
            "GALADRIEL_ROLE": "editor",
        }
        for key, path in (
            ("LIBRARY", self.cfg.library_path()),
            ("INBOX", self.cfg.inbox_path()),  # boîte d'arrivée locale, où l'on dépose des photos
            ("ATELIER", self.cfg.atelier_path()),  # le dossier que Syncthing partage avec le serveur (homelab#507)
            ("ARCHIVE", self.cfg.archive_path()),
        ):
            if path:
                extra[f"GALADRIEL_{key}_{INSTANCE.upper()}"] = str(path)
        return env_with_tools(extra)

    def archive_dir(self) -> Path:
        return self.cfg.archive_path() or self.data / "instances" / INSTANCE / "archive"

    def start(self) -> None:
        env = self.env()
        temporary = None
        if self.installed:
            library = self.cfg.library_path()
            if library:
                try:
                    library.mkdir(parents=True, exist_ok=True)
                except OSError as e:
                    raise SystemExit(f"Dossier de bibliothèque inutilisable ({library}) : {e}") from None
            temporary = ensure_instance(env, self.cfg.owner)
        self._logf = self.log.open("ab")
        self.proc = subprocess.Popen(
            [PYTHON, "-m", "uvicorn", "app.main:create_app", "--factory", "--host", "127.0.0.1"]
            + ["--port", str(self.port), "--log-level", "info"],
            cwd=SERVER,
            env=env,
            stdout=self._logf,
            stderr=subprocess.STDOUT,
            creationflags=POPEN_GROUP,
        )
        wait_ready(self.proc, self.url, self.log)
        if self.installed:
            self.password = ensure_credentials(
                self.url.rstrip("/"), self.cfg.owner, self.home / "owner.secret", temporary, env
            )

    def stop(self) -> None:
        if self.proc is not None:
            stop(self.proc)
            self.proc = None
        if self._logf is not None:
            self._logf.close()
            self._logf = None

    def restart(self, between: Callable[[], None] | None = None) -> None:
        """`between` : à faire pendant que le moteur est arrêté."""
        with self.lock:
            self.stop()
            if between is not None:
                between()
            self.start()

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None


class Services:
    """Ce qui tourne à côté du moteur une fois GalWin installé : appairage relu, transfert, envoi de l'archive."""

    def __init__(self, home: Path, cfg: Config, engine: Engine, local: LocalEngine, st):
        self.home, self.cfg, self.engine, self.local, self.st = home, cfg, engine, local, st
        self.archive: ArchiveSync | None = None  # l'envoi en cours, None s'il n'y en a pas
        self._archive_stop = threading.Event()

    def start(self) -> None:
        if not self.engine.installed:
            return
        threading.Thread(target=station_start, args=(self.home, self.cfg, self.st), daemon=True).start()
        self.start_archive()

    def start_archive(self) -> None:
        """Envoi de l'archive au serveur (`archive_mode` both / remote) : seulement une fois le PC relié, la liaison
        étant facultative ; jusque-là l'archive reste sur ce PC."""
        if self.archive is not None or not self.engine.installed or not self.cfg.remote_url:
            return
        if station_mod.Pairing.load(self.home) is None:
            return
        sync = build_archive_sync(self.home, self.cfg, self.engine.archive_dir(), busy=self.local.running)
        if sync:
            self.archive, self._archive_stop = sync, threading.Event()
            threading.Thread(target=archive_loop, args=(sync, self._archive_stop), daemon=True).start()

    def stop_archive(self) -> None:
        """Plus de passe après celle en cours (homelab#518) ; `start_archive` la relance une fois le PC relié, ou avec
        les nouveaux réglages (homelab#517)."""
        self._archive_stop.set()
        if self.archive is not None:
            self.archive.close()
        self.archive = None


def assemble(home: Path, cfg: Config, engine: Engine, st):
    """Ce qui relie la fenêtre au moteur et au serveur : `(local, publisher, link, services)`."""
    local = LocalEngine(engine.url.rstrip("/"), cfg.owner, lambda: engine.password)
    publisher = Publisher(home, cfg, st, local.post)
    services = Services(home, cfg, engine, local, st)
    link = Link(
        home,
        cfg,
        st,
        on_started=lambda started: setattr(publisher, "st", started),
        publisher=publisher,
        engine=local,
        services=services,
    )
    return local, publisher, link, services


def open_window(
    engine: Engine, home: Path, cfg: Config, publisher: Publisher, link: Link, services: Services, updater: Updater
) -> None:
    import webview  # ImportError : l'appelant retombe sur le navigateur

    folders = Folders(home, cfg, engine, services.local, publisher, link, services)

    class Bridge:
        """Exposé à la page comme `window.pywebview.api` (voir frontend/src/library/hostWindow.ts)."""

        def __init__(self) -> None:
            self.full = False

        def set_fullscreen(self, on: bool) -> bool:
            if bool(on) != self.full:
                win.toggle_fullscreen()
                self.full = bool(on)
            return self.full

        def sign_in(self) -> dict | None:
            """La page n'a pas de session : identifiants du propriétaire local, None avant l'installation."""
            if not engine.installed or not engine.password:
                return None
            return {"username": cfg.owner, "password": engine.password}

        def setup_status(self) -> dict:
            """Installation : étape en cours (`folders`, `server`, `done`) et dossiers déjà choisis."""
            return firstrun.status(cfg)

        def setup_pick(self, current: str = "") -> str:
            """Sélecteur de dossiers de Windows ; chaîne vide si annulé."""
            start = clean_path(current) if current else Path.home()
            while not start.is_dir() and start.parent != start:
                start = start.parent
            picked = win.create_file_dialog(webview.FileDialog.FOLDER, directory=str(start))
            return str(picked[0]) if picked else ""

        def setup_save(self, values: dict) -> dict:
            """Étape des dossiers : vérifiés, enregistrés, puis le moteur relancé avec eux (l'instance est créée)."""
            if engine.installed:
                return {"ok": False, "message": "Les dossiers sont déjà choisis.", "errors": {}}
            errors = firstrun.check(values or {}, home)
            if errors:
                return {"ok": False, "message": "", "errors": errors}
            try:
                firstrun.apply(cfg, values, home, engine.restart)
            except (Exception, SystemExit) as e:  # la fenêtre reçoit toujours la raison, le journal aussi
                print("Installation : échec, dossiers non retenus", flush=True)
                traceback.print_exc()
                return {"ok": False, "message": f"Le moteur n'a pas démarré avec ces dossiers : {e}", "errors": {}}
            folders = f"bibliothèque {cfg.library}, arrivée {cfg.inbox}, atelier {cfg.atelier}, archive {cfg.archive}"
            print(f"Installation : {folders}", flush=True)
            return {"ok": True, "message": "", "errors": {}}

        def setup_finish(self) -> dict:
            """Étape du serveur faite ou remise à plus tard : l'installation est terminée."""
            if not engine.installed:
                return {"ok": False, "message": "Choisissez d'abord les dossiers."}
            firstrun.finish(cfg, home)
            services.start_archive()
            return {"ok": True, "message": ""}

        def folders_status(self) -> dict:
            """Paramètres › Dossiers (homelab#517) : les quatre dossiers et le mode d'archive en service."""
            return folders.status()

        def folders_save(self, values: dict, confirmed: bool = False) -> dict:
            """Paramètres › Dossiers, « Enregistrer » ; `confirmed` : ce qu'il fallait savoir (`confirm`) a été lu."""
            return folders.save(values or {}, bool(confirmed))

        def process_inbox(self) -> dict:
            """Bouton « Traiter maintenant » de l'écran Lots (homelab#507)."""
            return station_mod.process_now(home, cfg)

        def server_inbox(self) -> dict | None:
            """Écran Lots (homelab#514) : photos en attente sur le serveur ou en route vers ce PC."""
            return link.inbox()

        def publish(self) -> dict:
            """Bouton « Publier » (homelab#508) : la publication part en tâche de fond ; suivie par `publish_status`."""
            return publisher.start()

        def publish_status(self) -> dict:
            return publisher.status()

        def server_status(self) -> dict:
            """Paramètres › Serveur : ce PC est-il relié au serveur ?"""
            return link.status()

        def server_pair(self, url: str, user: str, password: str, replace: bool = False, code: str = "") -> dict:
            """Paramètres › Serveur : appairage par un bouton (le mot de passe n'est pas gardé). `code` : double
            authentification du serveur, quand la réponse précédente l'a demandé (`code_required`, homelab#419)."""
            answer = link.pair(url, user, password, bool(replace), str(code or ""))
            if answer.get("ok"):
                services.start_archive()
            return answer

        def server_pair_cancel(self) -> dict:
            """La fenêtre renonce à relier ce PC : la session en attente est fermée."""
            return link.cancel_pair()

        def server_unlink_check(self) -> dict:
            """« Délier ce PC » (homelab#518) : est-ce possible, et que faut-il savoir avant ?"""
            return link.unlink_check()

        def server_unlink(self, force: bool = False) -> dict:
            """« Délier ce PC », confirmé ; `force` : le serveur ne répond pas, on délie quand même."""
            return link.unlink(bool(force))

        def server_shares(self, method: str, path: str, body: dict | None = None) -> dict:
            """Écran Partages (homelab#519) : les partages du serveur, avec le jeton du poste."""
            return link.shares(method, path, body)

        def update_status(self) -> dict:
            """Version installée, et nouvelle version à proposer (homelab#511)."""
            return updater.status()

        def update_check(self) -> dict:
            """Paramètres, « Rechercher une mise à jour » (homelab#535) : tout de suite, sans rien installer."""
            return updater.check_now()

        def update_install(self) -> dict:
            """Bouton « Installer » : téléchargement, puis GalWin se ferme et l'installeur prend la suite."""
            return updater.start(on_ready=win.destroy)

    icon = ROOT / "GalWin.ico"
    win = webview.create_window("GalWin", engine.page, width=1500, height=950, js_api=Bridge())
    webview.start(
        storage_path=str(home / "webview"),
        private_mode=False,
        user_agent=USER_AGENT,
        icon=str(icon) if icon.is_file() else None,
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", type=Path, default=default_home(), help="dossier de GalWin (défaut : %(default)s)")
    ap.add_argument("--library", help="dossier de la bibliothèque : installe sans écran (config.json)")
    ap.add_argument("--browser", action="store_true", help="navigateur par défaut au lieu de la fenêtre WebView2")
    ap.add_argument("--headless", action="store_true", help="ni fenêtre ni navigateur (smoke.py) : attend Ctrl-C")
    ap.add_argument("--publish", action="store_true", help="publie la bibliothèque vers le serveur, puis s'arrête")
    a = ap.parse_args()
    home = a.home.resolve()
    if windowed.ACTIVE:  # pas de console : les messages vont dans un journal
        windowed.log_to(home / "launcher.log")
        if not a.headless and not a.publish and not windowed.only_one(home):
            return 0
    utf8_console()
    # `finally` arrête alors le moteur (Ctrl+Break : c'est ainsi que `stop()` demande l'arrêt sous Windows)
    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: sys.exit(0))
    cfg = Config.load(home)
    if a.library:  # installation par script : les autres dossiers restent ceux des données de GalWin
        cfg.library = str(clean_path(a.library).resolve())
        cfg.inbox = cfg.inbox or str(home / "data" / "inbox" / INSTANCE)
        cfg.atelier = cfg.atelier or str(home / "data" / "inbox" / INSTANCE / ".atelier")
        cfg.archive = cfg.archive or str(home / "data" / "instances" / INSTANCE / "archive")
        cfg.setup_done = True
        cfg.save(home)
    if not cfg.folders_chosen and (a.headless or a.publish or a.browser):
        raise SystemExit("GalWin n'est pas installé : le lancer avec sa fenêtre (écran d'installation), ou --library.")
    web = static_dir()
    if not web:
        raise SystemExit("Interface construite introuvable : lancer `npm run build` dans frontend/.")

    (home / "data").mkdir(parents=True, exist_ok=True)
    rotate(home / "galwin.log")
    engine = Engine(home, cfg, web, cfg.port or free_port(18765))
    print(f"GalWin {version()} : {home}")
    if engine.installed:
        print(f"Bibliothèque : {cfg.library_path() or home / 'data' / 'instances' / INSTANCE / 'library'}")
        print(
            f"Archive : {cfg.archive_mode}"
            + (f" ({cfg.remote_url or 'aucun serveur'})" if cfg.archive_mode != "local" else " (PC seul)")
        )
    else:
        print("Premier lancement : écran d'installation dans la fenêtre")
    print(f"exiftool : {find_exiftool() or 'ABSENT (python client/poc/fetch_tools.py)'}\n")
    done = threading.Event()
    st = start_station(home, cfg) if engine.installed else None
    updater: Updater | None = None
    link: Link | None = None  # tient aussi le Syncthing lancé par un appairage fait dans la fenêtre
    try:
        engine.start()
        print(f"GalWin : {engine.url}", flush=True)
        local, publisher, link, services = assemble(home, cfg, engine, st)
        if a.publish:  # sans fenêtre : l'appairage relu, puis la publication
            station_start(home, cfg, st)
            answer = publisher.run()
            print(f"Publication : {answer['message']}", flush=True)
            return 0 if answer["ok"] else 1
        services.start()
        if PACKAGED and not a.headless:
            updater = Updater(home, version(), busy=lambda: publisher.status()["running"] or local.running())
            updater.watch(done)
        try:
            if a.headless:
                while engine.alive() or engine.lock.locked():
                    time.sleep(0.5)
            else:
                if a.browser:
                    raise ImportError
                updater_shown = updater or Updater(home, version(), installable=False)
                open_window(engine, home, cfg, publisher, link, services, updater_shown)
        except ImportError:
            print("Fenêtre non disponible (pywebview) : navigateur, connexion manuelle. Ctrl-C pour arrêter.")
            webbrowser.open(engine.page)
            while engine.alive():
                time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        done.set()
        if link is not None and link.services is not None:
            link.services.stop_archive()
        engine.stop()
        if link is not None:
            link.cancel_pair()  # une session du serveur attendait peut-être son code
        if link is not None and link.st is not None and link.st is not st:
            link.st.stop()
        if st is not None:
            st.stop()
    if updater is not None:
        updater.launch()  # tout est arrêté : l'installeur attend la fin de ce processus
    return 0


def run() -> int:
    """`main`, sans rien perdre quand il n'y a pas de console : une erreur est dite dans une boîte de message."""
    try:
        return main()
    except SystemExit as e:
        if not windowed.ACTIVE or not isinstance(e.code, str):
            raise
        message = e.code
        print(message, flush=True)
    except Exception as e:
        if not windowed.ACTIVE:
            raise
        traceback.print_exc()
        message = f"GalWin s'est arrêté ({type(e).__name__} : {e}). Détails dans launcher.log."
    windowed.tell(message)
    return 1


if __name__ == "__main__":
    sys.exit(run())
