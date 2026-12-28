"""Poste GalWin et serveur (homelab#507, G3) : appairage, jeton de poste, dossier atelier, « traiter maintenant ».

    python client/galwin/station.py pair    [--home DOSSIER] [--name NOM] [--replace]
    python client/galwin/station.py process [--home DOSSIER]
    python client/galwin/station.py status  [--home DOSSIER]

**Appairage** (une fois, et après une réinstallation du PC) : le mot de passe du propriétaire est demandé, sert à se
connecter au serveur le temps d'un appel, puis est oublié ; il n'est **jamais** écrit. Le PC envoie l'identifiant de son
Syncthing et un nom ; le serveur répond avec le sien, le dossier atelier à partager et un **jeton de poste**, gardé
chiffré (DPAPI, `station.token`). Avec la double authentification (homelab#419), le code est demandé après le mot de
passe, sur la même session (`OwnerSession`), qui reste en mémoire 10 minutes au plus. Ce jeton n'ouvre que l'archive,
le transfert, l'appairage, le scan après publication et la gestion des partages (homelab#519) ; il est révoqué quand le
poste est retiré ou remplacé. Un PC réinstallé a un nouvel identifiant Syncthing : `--replace` (mot de passe redonné).

**Dossier atelier** : le Syncthing du PC le partage avec le serveur, en envoi-réception ; c'est l'atelier du moteur
local (`GALADRIEL_ATELIER_GALWIN`). Ce qu'il faut pour le refaire à chaque lancement est dans `station.json` (rien de
secret). « Traiter maintenant » demande au serveur de déplacer la boîte d'arrivée dans l'atelier sans attendre le délai.

Jeton illisible (autre session Windows, profil restauré) ou révoqué : GalWin démarre quand même, l'archive et le
transfert attendent un nouvel appairage.
"""

from __future__ import annotations

import argparse
import getpass
import http.cookiejar
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from common import utf8_console
from config import INSTANCE, Config, default_home
from credentials import load as load_secret
from credentials import save as save_secret

TOKEN_FILE = "station.token"
STATE_FILE = "station.json"
# Motifs ignorés du dossier atelier : les mêmes que la console côté serveur (`app/sync/worker.py`, ATELIER_IGNORES).
ATELIER_IGNORES = ["(?d).*.tmp", "(?d)Thumbs.db", "(?d)desktop.ini", "(?d).DS_Store"]
# Bibliothèque publiée (homelab#508) : mêmes motifs que la console (`LIBRARY_IGNORES`) ; la corbeille et le journal
# du moteur (`.galadriel/`) restent sur le PC, `.galadriel.json` part.
LIBRARY_IGNORES = [
    "/.galadriel",
    "(?d).galadriel-*",
    "(?d).*.tmp",
    "(?d)*_exiftool_tmp",
    "(?d)Thumbs.db",
    "(?d)desktop.ini",
    "(?d).DS_Store",
]
SERVER_NAME = "Galadriel (serveur)"
# Partages du serveur, gérés depuis la fenêtre (homelab#519) : ces routes de `/api/shares`, et aucune autre
SHARE_ROUTES = [
    (r"/api/shares", {"GET", "POST"}),
    (r"/api/shares/choices", {"GET"}),
    (r"/api/shares/(preview|recipient)", {"POST"}),
    (r"/api/shares/[0-9a-f]{16}", {"GET", "PATCH", "DELETE"}),
    (r"/api/shares/[0-9a-f]{16}/secret", {"GET", "POST", "DELETE"}),
]
# Raisons d'un appairage refusé, dites à l'utilisateur (ligne de commande et écran Paramètres › Serveur)
PAIR_HINTS = {
    "station_exists": "un autre PC est déjà relié à ce serveur",
    "invalid_password": "identifiant ou mot de passe refusé",
    "invalid_credentials": "identifiant ou mot de passe refusé",
    "sync_disabled": "activer d'abord la synchro dans les Paramètres du serveur",
    "sync_unavailable": "la console du serveur n'a pas encore joint Syncthing",
    "backup_in_progress": "le serveur fait sa sauvegarde, réessayer dans quelques minutes",
    # homelab#419
    "invalid_code": "code incorrect ou déjà utilisé, attendre le suivant",
    "too_many_attempts": "trop d'essais, réessayer plus tard",
    "two_factor_unreadable": "utiliser un code de secours, ou faire réinitialiser la double authentification",
    "enroll_first": "ce serveur demande la double authentification : l'activer d'abord sur le site, en s'y connectant "
    "avec ce compte, puis relier ce PC",
    "second_factor_required": "le code a été donné il y a trop longtemps, recommencer",
    "login_expired": "la connexion a expiré, recommencer",
    # homelab#518
    "other_server": "ce PC est déjà relié à un autre serveur, ou le serveur a été réinstallé : le délier d'abord",
    "unlink_first": "le serveur ne connaît plus ce PC : le délier d'abord, puis le relier",
    "server_too_old": "mettre d'abord le serveur à jour : il ne sait pas encore reprendre un PC délié",
    "atelier_missing": "l'atelier ou la bibliothèque de ce PC est introuvable (disque absent ?). Le serveur croirait "
    "que tout a été supprimé : retrouver ces dossiers, puis relier",
    "files_changed": "l'atelier du serveur change en ce moment, réessayer dans une minute",
}
# Écriture de `station.json` : l'appairage relu en tâche de fond ne doit pas ressusciter un PC qu'on délie
STATE_LOCK = threading.RLock()


class Unreachable(Exception):
    """Serveur injoignable ou en erreur : réessayer plus tard."""


class Revoked(Unreachable):
    """Jeton refusé (401) : le poste a été retiré ou remplacé, il faut refaire l'appairage."""


class Refused(Exception):
    """Le serveur refuse la demande (4xx) ; `code` : sa raison (`station_exists`, `invalid_password`…)."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(f"HTTP {status} {code}")
        self.status, self.code = status, code


def call(opener, req: urllib.request.Request, timeout: float = 60) -> tuple[int, dict]:
    """Un appel JSON ; rend le code et le corps, lève `Unreachable` si le serveur ne répond pas."""
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, json.loads(body or b"{}")
        except ValueError:
            return e.code, {}
    except (urllib.error.URLError, OSError) as e:
        raise Unreachable(str(e)) from None


def json_request(url: str, body: object | None = None, method: str | None = None, headers: dict | None = None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    return urllib.request.Request(
        url, data, {"Content-Type": "application/json", **(headers or {})}, method=method or ("POST" if data else "GET")
    )


class StationApi:
    """Les routes du niveau `station`, avec le jeton du poste : aucune session, aucun mot de passe."""

    def __init__(self, base: str, token: str) -> None:
        self.base, self.token = base.rstrip("/"), token
        self.opener = urllib.request.build_opener()

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def send(self, make, timeout: float = 60) -> tuple[int, dict]:
        """`make(en-têtes)` construit la requête ; 401 lève `Revoked`, 5xx `Unreachable`."""
        status, body = call(self.opener, make(self.headers()), timeout)
        if status == 401:
            raise Revoked("jeton du poste refusé : refaire l'appairage (station.py pair)")
        if status >= 500:
            raise Unreachable(f"HTTP {status} {body.get('detail', '')}".strip())
        return status, body

    def get(self, path: str, timeout: float = 60) -> dict:
        status, body = self.send(lambda h: json_request(self.base + path, headers=h), timeout)
        if status != 200:
            raise Refused(status, str(body.get("detail", "")))
        return body

    def post(self, path: str, body: object) -> tuple[int, dict]:
        return self.send(lambda h: json_request(self.base + path, body, "POST", h))

    def process(self) -> dict:
        """« Traiter maintenant » : 202, le transfert part en tâche de fond sur le serveur."""
        status, body = self.post("/api/sync/station/process", {})
        if status != 202:
            raise Refused(status, str(body.get("detail", "")))
        return body


@dataclass
class Pairing:
    """Ce que l'appairage a appris du serveur : de quoi refaire la configuration de Syncthing à chaque lancement."""

    server_device_id: str
    folder_id: str
    folder_label: str
    server_addresses: list[str]
    library_id: str = ""  # dossier de la bibliothèque (homelab#508) ; vide : serveur d'avant G4
    library_label: str = ""
    server_id: str = ""  # identité de l'instance sur ce serveur (homelab#518) ; vide : serveur plus ancien

    @property
    def key(self) -> str:
        """Le serveur auquel se rapportent les états gardés sur ce PC (archive déjà envoyée…)."""
        return self.server_id or self.server_device_id

    def elsewhere(self, server_device_id: str, server_id: str) -> bool:
        """Un autre serveur, une autre instance, ou un Syncthing réinstallé : l'historique des suppressions ne vaut
        plus, il faut délier puis relier."""
        if server_device_id and server_device_id != self.server_device_id:
            return True
        return bool(self.server_id and server_id and server_id != self.server_id)

    @staticmethod
    def file(home: Path) -> Path:
        return home / STATE_FILE

    @classmethod
    def load(cls, home: Path) -> Pairing | None:
        try:
            raw = json.loads(cls.file(home).read_text(encoding="utf-8"))
            return cls(**{k: raw[k] for k in cls.__dataclass_fields__ if k in raw})
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def save(self, home: Path) -> None:
        tmp = self.file(home).with_suffix(".tmp")
        tmp.write_text(json.dumps(self.__dict__, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.file(home))


def atelier_path(home: Path, cfg: Config) -> Path:
    """L'atelier du moteur local, qui est le dossier partagé avec le serveur ; même règle que `InstancePaths`."""
    return cfg.atelier_path() or home / "data" / "inbox" / INSTANCE / ".atelier"


def library_path(home: Path, cfg: Config) -> Path:
    """La bibliothèque du moteur local, publiée vers le serveur ; même règle que `InstancePaths`."""
    return cfg.library_path() or home / "data" / "instances" / INSTANCE / "library"


def from_answer(body: dict) -> Pairing:
    """L'appairage tel que le serveur le décrit (`/api/sync/station/pair`)."""
    library = body.get("library") or {}
    return Pairing(
        body["server_device_id"],
        body["folder"]["id"],
        body["folder"]["label"],
        list(body.get("server_addresses") or ["dynamic"]),
        str(library.get("id") or ""),
        str(library.get("label") or ""),
        str(body.get("server_id") or ""),
    )


def write_library_ignores(folder: Path) -> None:
    """`.stignore` de la bibliothèque, écrit à côté des photos (jamais synchronisé) : le dossier est en pause hors
    publication, et Syncthing le lit à la reprise. Réécrit seulement s'il diffère."""
    wanted = "\n".join(LIBRARY_IGNORES) + "\n"
    target = folder / ".stignore"
    try:
        if target.read_text(encoding="utf-8") == wanted:
            return
    except OSError:
        pass
    tmp = folder / ".stignore.tmp"
    tmp.write_text(wanted, encoding="utf-8")
    os.replace(tmp, target)


def load_token(home: Path) -> str | None:
    return load_secret(home / TOKEN_FILE)


def station_api(home: Path, cfg: Config) -> StationApi | None:
    """Le client du serveur avec le jeton du poste ; None sans serveur réglé ou sans jeton lisible."""
    token = load_token(home)
    if not cfg.remote_url or not token:
        return None
    return StationApi(cfg.remote_url, token)


def addresses(cfg: Config, answer: list[str]) -> list[str]:
    """Adresses du serveur pour Syncthing : celles de `config.json` (`server_addresses`), sinon la découverte."""
    return list(cfg.server_addresses or answer or ["dynamic"])


def configure(
    st, home: Path, cfg: Config, p: Pairing, *, pause_library: bool = True, pause_atelier: bool = False
) -> None:
    """Le serveur et ses dossiers dans le Syncthing du PC (rejouable) : l'atelier en envoi-réception, sans versionnage
    ici (le serveur garde 30 jours de corbeille), temporaires du moteur ignorés ; la bibliothèque (homelab#508) en
    envoi seul et **en pause** : elle ne part qu'à la publication (`publish.py`). `pause_library=False` : la pause
    déjà en place est gardée telle quelle (appairage relu pendant qu'une publication a pu commencer). `pause_atelier` :
    déclaré sans rien échanger encore (changement de dossier, `folders.py`)."""
    folder = atelier_path(home, cfg)
    folder.mkdir(parents=True, exist_ok=True)
    st.add_device(p.server_device_id, SERVER_NAME, addresses(cfg, p.server_addresses))
    st.add_folder(p.folder_id, p.folder_label, folder, "sendreceive", [p.server_device_id], paused=pause_atelier)
    st.set_ignores(p.folder_id, ATELIER_IGNORES)
    if p.library_id:
        library = library_path(home, cfg)
        library.mkdir(parents=True, exist_ok=True)
        write_library_ignores(library)
        paused = True
        if not pause_library:
            current = next((f for f in st.folders() if f["id"] == p.library_id), None)
            paused = True if current is None else bool(current.get("paused"))
        st.add_folder(p.library_id, p.library_label, library, "sendonly", [p.server_device_id], paused=paused)


class OwnerSession:
    """La session du propriétaire, le temps de relier ce PC : en mémoire seulement, 10 minutes au plus, puis fermée.
    Le mot de passe n'y est pas gardé.

    `step` : `full`, ou `totp` tant que le code de la double authentification n'est pas donné. `factor` : un code a été
    validé ; il ne sert qu'une fois, donc la session est gardée pour « Remplacer l'ancien PC »."""

    LIFETIME = 600.0  # secondes ; le serveur a la même limite

    def __init__(self, cfg: Config, password: str) -> None:
        """Lève `Refused` (mot de passe, `enroll_first`) ou `Unreachable`."""
        if not cfg.remote_url or not cfg.remote_user:
            raise SystemExit("Renseigner `remote_url` et `remote_user` dans config.json d'abord.")
        self.base, self.user = cfg.remote_url.rstrip("/"), cfg.remote_user
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.factor = self.closed = False
        body = self._enter("/api/auth/login", {"username": self.user, "password": password})
        self.step = str(body.get("step") or "full")  # serveur d'avant homelab#419 : pas d'étape
        if self.step not in ("full", "totp"):
            self.close()
            raise Refused(403, "enroll_first")

    def _enter(self, path: str, body: dict) -> dict:
        status, out = self.call("POST", path, body)
        if status != 200:
            raise Refused(status, str(out.get("detail", "")))
        self.ends = time.monotonic() + self.LIFETIME
        return out

    def call(self, method: str, path: str, body: object | None = None) -> tuple[int, dict]:
        return call(self.opener, json_request(self.base + path, body, method))

    @property
    def expired(self) -> bool:
        return time.monotonic() >= self.ends

    def code(self, code: str) -> None:
        """Code de l'application d'authentification, ou de secours ; lève `Refused` s'il est faux."""
        try:
            self._enter("/api/auth/totp", {"code": code})
        except Refused as e:
            raise Refused(e.status, "login_expired" if e.status == 401 else e.code) from None
        self.step, self.factor = "full", True

    def close(self) -> None:
        """Ferme la session sur le serveur (rejouable) ; injoignable, elle y expire seule."""
        if self.closed:
            return
        self.closed, self.ends = True, 0.0
        try:
            call(self.opener, json_request(self.base + "/api/auth/logout", {}), timeout=10)
        except Unreachable:
            pass


def pair(
    home: Path,
    cfg: Config,
    device_id: str,
    *,
    name: str,
    replace: bool,
    password: str,
    session: OwnerSession | None = None,
    resume: Callable[[Path, Config, StationApi, Pairing], None] | None = None,
) -> Pairing:
    """Appairage : connexion du propriétaire le temps de l'appel, puis jeton gardé chiffré. `password` n'est ni gardé
    ni écrit ; il n'est envoyé une seconde fois que pour un remplacement (`replace`). Lève `Refused`, `Unreachable`.

    `session` : déjà ouverte, code compris (homelab#419) ; fermée au succès, laissée à l'appelant en cas de refus.

    `resume` (`relink.resume`) : la reprise d'un PC qui n'était pas relié, faite **avant** d'écrire l'appairage ; si
    elle échoue, le PC reste non relié et Syncthing ne reçoit aucun dossier."""
    own, session = session is None, session or OwnerSession(cfg, password)
    current, done = Pairing.load(home), False
    try:
        if session.step != "full":
            raise Refused(403, "code_required")
        if current is not None:  # déjà relié : au même serveur seulement
            status, seen = session.call("GET", "/api/sync/station")
            if status == 200 and current.elsewhere(
                str(seen.get("server_device_id") or ""), str(seen.get("server_id") or "")
            ):
                raise Refused(409, "other_server")
            # retiré du serveur, ou remplacé : son Syncthing a oublié les suppressions, il faut la reprise (`relink.py`)
            if status == 200 and (seen.get("station") or {}).get("device_id") != device_id:
                raise Refused(409, "unlink_first")
        payload = {"device_id": device_id, "name": name, "replace": replace}
        if replace:
            payload["password"] = password
        status, body = session.call("POST", "/api/sync/station/pair", payload)
        if status != 200:
            raise Refused(status, str(body.get("detail", "")))
        done = True
    finally:
        if own or done:
            session.close()  # la session ne sert qu'à cet appel
    p = from_answer(body)
    if current is None and resume is not None:
        resume(home, cfg, StationApi(session.base, body["token"]), p)
    with STATE_LOCK:
        save_secret(home / TOKEN_FILE, body["token"])
        p.save(home)
    return p


def unpair(home: Path) -> None:
    """Efface l'appairage et le jeton : à partir d'ici, le PC n'est plus relié (homelab#518)."""
    with STATE_LOCK:
        Pairing.file(home).unlink(missing_ok=True)
        (home / TOKEN_FILE).unlink(missing_ok=True)


def refresh(home: Path, cfg: Config, device_id: str) -> Pairing | None:
    """Au lancement, avec le jeton : relit l'ID du serveur et le dossier (idempotent, aucun nouveau jeton). None si le
    serveur est injoignable (on garde `station.json`) ou si le PC a été délié entre-temps. Lève `Revoked` si le jeton ne
    vaut plus, `Refused` si ce n'est plus le poste déclaré (PC réinstallé : refaire l'appairage) ou plus le même serveur
    (`other_server` : l'historique des suppressions ne vaut plus, délier puis relier)."""
    api = station_api(home, cfg)
    if api is None:
        return None
    try:
        status, body = api.post("/api/sync/station/pair", {"device_id": device_id, "name": station_name(cfg)})
    except Revoked:
        raise
    except Unreachable:
        return None
    if status != 200:
        raise Refused(status, str(body.get("detail", "")))
    p = from_answer(body)
    with STATE_LOCK:
        current = Pairing.load(home)
        if current is None or load_token(home) != api.token:
            return None
        if current.elsewhere(p.server_device_id, p.server_id):
            raise Refused(409, "other_server")
        p.save(home)
    return p


def forget_old_secret(home: Path) -> bool:
    """`remote.secret` (mot de passe du serveur gardé avant le jeton de poste) ne sert plus : retiré une fois le PC
    appairé (homelab#507). Rend vrai s'il y en avait un."""
    old = home / "remote.secret"
    try:
        old.unlink()
    except FileNotFoundError:
        return False
    return True


def process_now(home: Path, cfg: Config) -> dict:
    """« Traiter maintenant » vu de la fenêtre (bouton de l'écran Lots) : `{"ok", "message"}`, jamais d'exception."""
    api = station_api(home, cfg)
    if api is None:
        return {"ok": False, "message": "Ce PC n'est pas encore relié au serveur (appairage à faire)."}
    try:
        body = api.process()
    except Revoked:
        return {"ok": False, "message": "Le serveur ne reconnaît plus ce PC : refaire l'appairage."}
    except Unreachable:
        return {"ok": False, "message": "Serveur injoignable pour l'instant : réessayer plus tard."}
    except Refused as e:
        return {"ok": False, "message": f"Le serveur refuse ({e.code or e.status})."}
    if not body.get("started"):
        return {"ok": True, "message": "Le serveur envoie déjà les photos : elles arrivent dans l'atelier."}
    return {"ok": True, "message": "Le serveur envoie les photos reçues : elles arrivent dans l'atelier d'ici peu."}


def shares_call(home: Path, cfg: Config, method: str, path: str, body: object | None = None) -> dict:
    """Une demande de l'écran Partages, transmise au serveur avec le jeton du poste (homelab#519). Rend `{"status",
    "body", "address", "error"}`, jamais d'exception : `status` 0 et `error` (à montrer) si le serveur n'a pas pu
    répondre ou ne laisse pas faire ; rien n'est alors créé ni modifié. `address` : celle de la liaison, pour les
    liens."""

    def refused(message: str) -> dict:
        return {"status": 0, "body": {}, "address": "", "error": message}

    if not any(method in methods and re.fullmatch(route, path) for route, methods in SHARE_ROUTES):
        return refused("Demande inconnue.")
    api = station_api(home, cfg)
    if api is None:
        return refused("Ce PC n'est pas relié au serveur : le relier dans Paramètres › Serveur.")
    try:
        status, answer = call(api.opener, json_request(api.base + path, body, method, api.headers()), timeout=30)
    except Unreachable:
        return refused(
            "Serveur injoignable pour l'instant : les partages ne peuvent être ni lus, ni créés, ni modifiés. "
            "Réessayez plus tard."
        )
    detail = answer.get("detail") if isinstance(answer, dict) else None
    if status == 401 and detail == "invalid_station_token":
        return refused("Le serveur ne reconnaît plus ce PC : le relier de nouveau dans Paramètres › Serveur.")
    if status in (401, 403):  # serveur d'avant homelab#519 : ces routes y demandent la session du propriétaire
        return refused("Ce serveur ne permet pas encore de gérer les partages depuis GalWin : mettez-le à jour.")
    if status == 503 and detail == "backup_in_progress":
        return refused("Le serveur fait sa sauvegarde : réessayez dans quelques minutes.")
    if status >= 500:
        return refused(f"Le serveur est en erreur (HTTP {status}) : réessayez plus tard.")
    return {"status": status, "body": answer, "address": api.base, "error": ""}


UNREACHABLE = "Serveur injoignable pour l'instant."
UNKNOWN_PC = "Le serveur ne reconnaît plus ce PC : le délier, puis le relier (Paramètres › Serveur)."
OTHER_SERVER = "Ce n'est plus le même serveur (réinstallé ?) : délier ce PC, puis le relier (Paramètres › Serveur)."


def server_problem(home: Path, cfg: Config) -> str:
    """Pourquoi les fonctions du serveur ne marchent pas en ce moment, à montrer tel quel ; vide si tout va."""
    return _read_station(home, cfg)[1]


def _read_station(home: Path, cfg: Config) -> tuple[dict, str]:
    pairing, api = Pairing.load(home), station_api(home, cfg)
    if pairing is None:
        return {}, ""
    if api is None:
        return {}, UNKNOWN_PC
    try:
        body = api.get("/api/sync/station", timeout=10)
    except Revoked:
        return {}, UNKNOWN_PC
    except (Unreachable, Refused):
        return {}, UNREACHABLE
    if pairing.elsewhere(str(body.get("server_device_id") or ""), str(body.get("server_id") or "")):
        return body, OTHER_SERVER
    return body, ""


def server_inbox(home: Path, cfg: Config) -> dict:
    """Ce qui attend sur le serveur (homelab#514), en nombres. Serveur injoignable ou trop ancien, jeton refusé :
    rien en attente et `problem` dit pourquoi, jamais d'exception (la fenêtre le relit sans cesse)."""
    body, problem = _read_station(home, cfg)
    inbox = body.get("inbox") or {}
    return {
        "receiving": int(inbox.get("receiving") or 0),
        "waiting": int(inbox.get("waiting") or 0),
        "unreadable": int(inbox.get("unreadable") or 0),
        "transfer_at": inbox.get("transfer_at"),
        "transferring": bool((body.get("transfer") or {}).get("running")),
        "backup": bool(body.get("backup_in_progress")),
        "problem": problem,
    }


def station_name(cfg: Config) -> str:
    return (cfg.station_name or socket.gethostname() or "PC")[:60]


def _sign_in(cfg: Config, password: str) -> OwnerSession:
    """Ligne de commande : ouvre la session du propriétaire, en demandant le code s'il le faut (trois essais)."""
    session = OwnerSession(cfg, password)
    for left in (2, 1, 0):
        if session.step == "full":
            break
        try:
            session.code(input("Code de l'application d'authentification, ou code de secours : "))
        except Refused as e:
            if e.code != "invalid_code" or not left:
                session.close()
                raise
            print("Code incorrect ou déjà utilisé : attendre le suivant.")
        except BaseException:  # Ctrl+C, serveur injoignable
            session.close()
            raise
    return session


def main() -> int:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=["pair", "process", "status"])
    ap.add_argument("--home", type=Path, default=default_home())
    ap.add_argument("--name", help="nom du PC vu du serveur (défaut : station_name de config.json, sinon l'hôte)")
    ap.add_argument("--replace", action="store_true", help="remplace un autre PC déjà déclaré (PC réinstallé)")
    a = ap.parse_args()
    home = a.home.resolve()
    cfg = Config.load(home)
    if a.command == "pair":
        import relink  # ces deux modules importent celui-ci
        from syncthing import Syncthing

        if not (home / "data" / "instances" / INSTANCE).is_dir():
            # l'atelier est dans la boîte d'arrivée de l'instance : créé avant elle, il ferait refuser sa création
            raise SystemExit(f"Lancer GalWin une première fois (launcher.py --home {home}), puis l'appairage.")

        session = None
        password = getpass.getpass(f"Mot de passe de « {cfg.remote_user} » sur {cfg.remote_url} (non gardé) : ")
        try:
            session = _sign_in(cfg, password)
            with Syncthing(home) as st:  # après le code : rien ne tourne pendant qu'on l'attend
                if Pairing.load(home) is None:
                    relink.clean(st)
                replace = a.replace
                while True:
                    try:
                        p = pair(
                            home,
                            cfg,
                            st.my_id(),
                            name=a.name or station_name(cfg),
                            replace=replace,
                            password=password,
                            session=session,
                            resume=relink.resume,
                        )
                        break
                    except Refused as e:
                        # un code ne sert qu'une fois : le remplacement se décide sur la même session
                        if e.code != "station_exists" or replace or not session.factor:
                            raise
                        asked = input("Un autre PC est déjà relié. Ce PC le remplace-t-il (PC réinstallé) ? [o/N] ")
                        if asked.strip().lower() not in ("o", "oui"):
                            raise
                        replace = True
                configure(st, home, cfg, p)
        except Refused as e:
            hint = PAIR_HINTS.get(e.code, "")
            if e.code == "station_exists":
                hint += " : relancer avec --replace (PC réinstallé)"
            raise SystemExit(f"Appairage refusé : {e}" + (f" ({hint})" if hint else "")) from None
        except Unreachable as e:
            raise SystemExit(f"Serveur : {e}") from None
        finally:
            password = ""
            if session is not None:
                session.close()
        print(f"Appairé : serveur {p.server_device_id[:7]}…, dossier {p.folder_id} -> {atelier_path(home, cfg)}")
        if forget_old_secret(home):
            print("remote.secret, qui ne sert plus, est supprimé.")
        return 0
    api = station_api(home, cfg)
    if api is None:
        raise SystemExit("Pas de jeton de poste lisible : python client/galwin/station.py pair")
    try:
        if a.command == "process":
            body = api.process()
            print("Transfert lancé sur le serveur." if body.get("started") else "Un transfert est déjà en cours.")
        else:
            print(json.dumps(api.get("/api/sync/station"), ensure_ascii=False, indent=2))
    except (Unreachable, Refused) as e:
        raise SystemExit(f"Serveur : {e}") from None
    return 0


if __name__ == "__main__":
    sys.exit(main())
