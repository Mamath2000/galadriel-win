"""Mise à jour de GalWin en un clic (homelab#511).

La dernière version **promue** (`make docker-promote`) est lue dans les releases du dépôt GitHub, au lancement puis
toutes les 12 heures, ou à la demande (Paramètres, homelab#535) ; une version dev y est une préversion, que cette
adresse ne rend jamais. « Installer » télécharge l'installeur, vérifie l'empreinte SHA-256 que GitHub en donne, ferme
GalWin proprement (moteur, Syncthing), puis lance l'installeur, qui remplace la version et rouvre GalWin. Réglages et
photos ne sont pas dans le dossier du programme.

Rien ne s'installe sans le clic. Seule cette lecture est faite sans rien demander ; elle n'envoie rien de l'utilisateur.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

REPO = "Mamath2000/galadriel-win"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOADS = f"https://github.com/{REPO}/releases/download/"
ASSET = re.compile(r"GalWin-Setup-\d+\.\d+\.\d+\.exe")
EVERY = 12 * 3600
HEADERS = {"User-Agent": "GalWin"}


class UpdateError(Exception):
    """Mise à jour impossible : message pour l'utilisateur."""


def parse(text: str) -> tuple[int, ...] | None:
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", text)
    return tuple(map(int, m.groups())) if m else None


class Updater:
    def __init__(
        self,
        home: Path,
        current: str,
        busy: Callable[[], bool] = lambda: False,
        *,
        api: str = API,
        downloads: str = DOWNLOADS,
        installable: bool = True,  # faux depuis le dépôt : aucun installeur n'y serait lancé
    ) -> None:
        self.folder, self.current, self.busy = home / "updates", current, busy
        self.api, self.downloads, self.installable = api, downloads, installable
        self._lock = threading.Lock()
        self._found: dict | None = None  # version, page, url, sha256, size
        self._unready: str | None = None  # version publiée, mais sans installeur (il arrive quelques minutes après)
        self._state = {"running": False, "progress": None, "message": ""}
        self.installer: Path | None = None

    # --- recherche ---------------------------------------------------------------------------------------------------

    def watch(self, done: threading.Event) -> None:
        def loop() -> None:
            shutil.rmtree(self.folder, ignore_errors=True)  # l'installeur de la mise à jour précédente
            while True:
                try:
                    self.check()
                except Exception as e:  # noqa: BLE001 - hors ligne, limite de GitHub : au prochain tour
                    print(f"Mise à jour : non vérifiée ({type(e).__name__}: {e})", flush=True)
                if done.wait(EVERY):
                    return

        threading.Thread(target=loop, name="mise-a-jour", daemon=True).start()

    def check(self) -> bool:
        """Lit la dernière release ; vrai si elle est plus récente et a un installeur à l'empreinte connue."""
        with urllib.request.urlopen(urllib.request.Request(self.api, headers=HEADERS), timeout=20) as r:
            release = json.loads(r.read())
        latest, mine = parse(str(release.get("tag_name"))), parse(self.current)
        found = unready = None
        if latest and mine and latest > mine and not release.get("prerelease") and not release.get("draft"):
            unready = ".".join(map(str, latest))
            for a in release.get("assets", ()):
                digest = re.fullmatch(r"sha256:([0-9a-f]{64})", a.get("digest") or "")
                url = a.get("browser_download_url", "")
                if ASSET.fullmatch(a.get("name", "")) and digest and url.startswith(self.downloads):
                    found = {
                        "version": ".".join(map(str, latest)),
                        "page": release.get("html_url", ""),
                        "url": url,
                        "name": a["name"],
                        "sha256": digest[1],
                        "size": int(a.get("size") or 0),
                    }
        with self._lock:
            if not self._state["running"]:  # jamais changée sous un téléchargement
                self._found, self._unready = found, None if found else unready
        return found is not None

    def check_now(self) -> dict:
        """« Rechercher une mise à jour » : l'état, et `answer`, à montrer tel quel (vide : version à installer)."""
        with self._lock:
            running = self._state["running"]
            if not running:
                self._state["message"] = ""  # l'échec d'une installation précédente
        if running:
            return {"ok": True, "answer": "", "state": self.status()}
        ok, answer = False, ""
        try:
            if not self.check():
                answer = "GalWin est à jour."
                if self._unready:
                    answer = (
                        f"GalWin {self._unready} est publié, mais son installeur n'est pas encore prêt : "
                        "réessayez dans quelques minutes."
                    )
            ok = True
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                answer = "Vérification impossible : GitHub limite le nombre de demandes. Réessayez dans une heure."
            else:
                answer = f"Vérification impossible : GitHub a répondu une erreur ({e.code})."
        except OSError:  # hors ligne, délai dépassé
            answer = "Vérification impossible : GitHub ne répond pas. Vérifiez la connexion à Internet."
        except Exception as e:  # noqa: BLE001 - la fenêtre reçoit toujours une réponse
            answer = f"Vérification impossible ({type(e).__name__})."
        return {"ok": ok, "answer": answer, "state": self.status()}

    def status(self) -> dict:
        with self._lock:
            f = self._found
            return {
                "current": self.current,
                "latest": f and f["version"],
                "page": f and f["page"],
                "installable": self.installable,
                **self._state,
            }

    # --- installation ------------------------------------------------------------------------------------------------

    def _set(self, **values) -> None:
        with self._lock:
            self._state.update(values)

    def start(self, on_ready: Callable[[], None]) -> dict:
        """Télécharge en tâche de fond, puis appelle `on_ready`, qui ferme la fenêtre ; le lanceur, une fois tout
        arrêté, appelle `launch`."""
        with self._lock:
            if self._state["running"] or self._found is None:
                start = False
            else:
                start = True
                self._state.update(running=True, progress=0, message="")
        if start:
            threading.Thread(target=self._install, args=(on_ready,), name="installation", daemon=True).start()
        return self.status()

    def _install(self, on_ready: Callable[[], None]) -> None:
        try:
            self._check_idle()
            path = self.download()
            self._check_idle()  # un travail a pu commencer pendant le téléchargement
            self.installer = path
            on_ready()
        except UpdateError as e:
            self.installer = None
            self._set(running=False, progress=None, message=str(e))
        except Exception as e:  # noqa: BLE001 - la fenêtre reçoit toujours une réponse
            self.installer = None
            self._set(running=False, progress=None, message=f"Mise à jour impossible ({type(e).__name__} : {e}).")

    def _check_idle(self) -> None:
        try:
            busy = self.busy()
        except Exception:  # noqa: BLE001 - moteur pas encore installé : rien en cours
            busy = False
        if busy:
            raise UpdateError("Un export ou une publication est en cours : réessayez quand ce sera terminé.")

    def download(self) -> Path:
        with self._lock:
            found = dict(self._found or {})
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / found["name"]
        part = path.with_suffix(".part")
        digest, done = hashlib.sha256(), 0
        try:
            with (
                urllib.request.urlopen(urllib.request.Request(found["url"], headers=HEADERS), timeout=60) as r,
                part.open("wb") as out,
            ):
                while chunk := r.read(1 << 18):
                    out.write(chunk)
                    digest.update(chunk)
                    done += len(chunk)
                    if found["size"]:
                        self._set(progress=min(100, done * 100 // found["size"]))
        except OSError as e:
            part.unlink(missing_ok=True)
            raise UpdateError(f"Téléchargement interrompu ({e}) : réessayez.") from None
        if digest.hexdigest() != found["sha256"]:
            part.unlink(missing_ok=True)
            raise UpdateError("Le fichier téléchargé n'est pas celui qui a été publié : il a été supprimé.")
        part.replace(path)
        return path

    def launch(self) -> None:
        """Lance l'installeur téléchargé, s'il y en a un : barre de progression seule, puis GalWin rouvert."""
        if self.installer is None:
            return
        print(f"Mise à jour : {self.installer.name}", flush=True)
        subprocess.Popen(
            [str(self.installer), "/SILENT", "/NORESTART", "/RELAUNCH=1"],
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
            close_fds=True,
        )
