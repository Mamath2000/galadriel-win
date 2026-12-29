"""Syncthing embarqué de GalWin (homelab#507, G3) : démarrage, arrêt et pilotage par l'API REST locale.

Un `Syncthing` possède son dossier (`<home>/syncthing/` : configuration, clé d'appareil, journal), une clé d'API
gardée dans `api-key.txt` et une interface liée à `127.0.0.1` seulement. Ce module ne décide de rien : appairage,
choix des dossiers et sens de synchro sont l'affaire de l'appelant.

    with Syncthing(home) as st:
        st.add_device(server_id, "serveur")
        st.add_folder("galadriel.<instance>.atelier", "Galadriel · atelier", path, "sendreceive", [server_id])
        st.set_paused("galwin-library", True)
"""

from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from common import IS_WIN, POPEN_GROUP, env_with_tools, find_syncthing, free_port, rotate, stop

FOLDER_TYPES = ("sendreceive", "sendonly", "receiveonly")


class SyncthingError(Exception):
    pass


class Syncthing:
    def __init__(self, home: Path, binary: str | None = None) -> None:
        self.home = home / "syncthing"
        self.binary = binary or find_syncthing()
        self.port = 0
        self.proc: subprocess.Popen | None = None
        self.key = ""

    # --- processus -------------------------------------------------------------------------------------------------

    def __enter__(self) -> Syncthing:
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, timeout: float = 60) -> str:
        """Lance Syncthing et attend son API ; rend l'identifiant de l'appareil."""
        if self.running:
            return self.my_id()
        if not self.binary:
            raise SyncthingError("Syncthing introuvable (python client/poc/fetch_tools.py)")
        self.home.mkdir(parents=True, exist_ok=True)
        keyfile = self.home / "api-key.txt"
        self.key = keyfile.read_text(encoding="utf-8").strip() if keyfile.is_file() else ""
        if not self.key:
            self.key = uuid.uuid4().hex
            keyfile.write_text(self.key, encoding="utf-8")
        self.port = free_port(18384)
        env = env_with_tools(
            {
                "STGUIAPIKEY": self.key,
                "STNOUPGRADE": "1",  # les mises à jour viennent de GalWin, pas de Syncthing
                "STNORESTART": "1",  # pas de processus moniteur : un seul processus à arrêter
                "STNODEFAULTFOLDER": "1",  # pas de dossier « Default Folder » dans le profil de l'utilisateur
            }
        )
        rotate(self.home / "syncthing.log")
        log = (self.home / "syncthing.log").open("ab")
        self.proc = subprocess.Popen(
            [self.binary, "serve", "--home", str(self.home), "--no-browser", "--gui-address", f"127.0.0.1:{self.port}"],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=POPEN_GROUP,
        )
        log.close()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise SyncthingError(f"Syncthing s'est arrêté (voir {self.home / 'syncthing.log'})")
            try:
                return self.my_id()
            except (SyncthingError, OSError):
                time.sleep(0.4)
        self.stop()
        raise SyncthingError(f"Syncthing ne répond pas (voir {self.home / 'syncthing.log'})")

    def stop(self) -> None:
        stop(self.proc)
        self.proc = None

    # --- API REST --------------------------------------------------------------------------------------------------

    def call(self, method: str, path: str, body: object | None = None, timeout: float = 10) -> object:
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data,
            {"X-API-Key": self.key, "Content-Type": "application/json"},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            raise SyncthingError(
                f"{method} {path} : HTTP {e.code} {e.read()[:300].decode('utf-8', 'replace')}"
            ) from None
        return json.loads(raw) if raw else {}

    def my_id(self) -> str:
        return self.call("GET", "/rest/system/status", timeout=2)["myID"]  # type: ignore[index]

    def set_options(self, **options: object) -> None:
        """Modifie `options` de la configuration (ex. `listenAddresses=["tcp://127.0.0.1:22001"]`)."""
        self.call("PATCH", "/rest/config/options", options)

    def isolate(self, listen_port: int) -> None:
        """Appareil qui ne parle qu'en local : ni découverte, ni relais, ni UPnP, ni statistiques. Pour les essais."""
        self.set_options(
            listenAddresses=[f"tcp://127.0.0.1:{listen_port}"],
            globalAnnounceEnabled=False,
            localAnnounceEnabled=False,
            relaysEnabled=False,
            natEnabled=False,
            urAccepted=-1,
        )

    # --- appareils -------------------------------------------------------------------------------------------------

    def devices(self) -> list[dict]:
        return self.call("GET", "/rest/config/devices")  # type: ignore[return-value]

    def add_device(self, device_id: str, name: str, addresses: list[str] | None = None) -> None:
        """Ajoute ou met à jour un appareil. Jamais `introducer` ni acceptation automatique des dossiers."""
        cfg = {
            "deviceID": device_id,
            "name": name,
            "addresses": addresses or ["dynamic"],
            "autoAcceptFolders": False,
            "introducer": False,
        }
        self.call("PUT", "/rest/config/devices/" + urllib.parse.quote(device_id), cfg)

    def remove_device(self, device_id: str) -> None:
        self.call("DELETE", "/rest/config/devices/" + urllib.parse.quote(device_id))

    def connected(self, device_id: str) -> bool:
        conns = self.call("GET", "/rest/system/connections")["connections"]  # type: ignore[index]
        return bool(conns.get(device_id, {}).get("connected"))

    # --- dossiers --------------------------------------------------------------------------------------------------

    def folders(self) -> list[dict]:
        return self.call("GET", "/rest/config/folders")  # type: ignore[return-value]

    def add_folder(
        self,
        folder_id: str,
        label: str,
        path: Path,
        kind: str,
        devices: list[str],
        paused: bool = False,
        trash_days: int = 0,
    ) -> None:
        """Ajoute ou met à jour un dossier partagé avec `devices` (en plus de cet appareil, ajouté par Syncthing).
        `trash_days` > 0 : ce que Syncthing supprime ou remplace va dans `.stversions/` pour ce nombre de jours."""
        if kind not in FOLDER_TYPES:
            raise ValueError(f"type de dossier inconnu : {kind!r}")
        cfg = {
            "id": folder_id,
            "label": label,
            "path": str(path),
            "type": kind,
            "devices": [{"deviceID": d} for d in [self.my_id(), *devices]],
            "paused": paused,
            "fsWatcherEnabled": True,
        }
        if trash_days:
            cfg["versioning"] = {"type": "trashcan", "params": {"cleanoutDays": str(trash_days)}}
        self.call("PUT", "/rest/config/folders/" + urllib.parse.quote(folder_id), cfg)

    def set_ignores(self, folder_id: str, patterns: list[str]) -> None:
        """Remplace les motifs ignorés du dossier (`.stignore`, jamais synchronisé : à poser de chaque côté)."""
        self.call("POST", "/rest/db/ignores?folder=" + urllib.parse.quote(folder_id), {"ignore": patterns})

    def ignores(self, folder_id: str) -> list[str]:
        return self.call("GET", "/rest/db/ignores?folder=" + urllib.parse.quote(folder_id)).get("ignore") or []  # type: ignore[union-attr]

    def remove_folder(self, folder_id: str) -> None:
        """Retire le dossier de Syncthing ; les fichiers du disque ne sont pas touchés."""
        self.call("DELETE", "/rest/config/folders/" + urllib.parse.quote(folder_id))

    def set_paused(self, folder_id: str, paused: bool) -> None:
        self.call("PATCH", "/rest/config/folders/" + urllib.parse.quote(folder_id), {"paused": paused})

    def folder_status(self, folder_id: str) -> dict:
        """`state` (idle, scanning, syncing…), `needFiles`, `receiveOnlyChangedFiles`, `globalFiles`, etc."""
        return self.call("GET", "/rest/db/status?folder=" + urllib.parse.quote(folder_id))  # type: ignore[return-value]

    def completion(self, folder_id: str, device_id: str) -> tuple[float, int]:
        """Pourcentage (0-100) de ce que `device_id` a reçu de `folder_id`, et nombre d'éléments qu'il attend encore.
        Le pourcentage compte des octets : il vaut 100 s'il ne manque qu'un fichier vide, 95 si ce n'est qu'une
        suppression. Seul le nombre dit que tout est reçu."""
        q = urllib.parse.urlencode({"folder": folder_id, "device": device_id})
        got: dict = self.call("GET", "/rest/db/completion?" + q)  # type: ignore[assignment]
        return float(got["completion"]), int(got.get("needItems") or 0) + int(got.get("needDeletes") or 0)

    def rescan(self, folder_id: str, timeout: float = 10) -> None:
        self.call("POST", "/rest/db/scan?folder=" + urllib.parse.quote(folder_id), timeout=timeout)

    def first_needed(self, folder_id: str, device_id: str, limit: int) -> list[str]:
        """Les premiers éléments que `device_id` attend, dossiers et suppressions compris : pour les nommer."""
        q = urllib.parse.urlencode({"folder": folder_id, "device": device_id, "page": 1, "perpage": limit})
        files = self.call("GET", "/rest/db/remoteneed?" + q, timeout=30).get("files") or []  # type: ignore[union-attr]
        return [f["name"].replace("\\", "/") if IS_WIN else f["name"] for f in files]

    def remote_need(self, folder_id: str, device_id: str) -> list[str]:
        """Fichiers dont `device_id` n'a pas la dernière version, suppressions comprises ; marche aussi s'il est hors
        ligne, d'après ce qu'il avait annoncé."""
        names: list[str] = []
        page = 1
        while True:
            q = urllib.parse.urlencode({"folder": folder_id, "device": device_id, "page": page, "perpage": 5000})
            files = self.call("GET", "/rest/db/remoteneed?" + q, timeout=60).get("files") or []  # type: ignore[union-attr]
            names += [f["name"] for f in files if f.get("type") != "FILE_INFO_TYPE_DIRECTORY"]
            if len(files) < 5000:
                return names
            page += 1
