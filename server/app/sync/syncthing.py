"""Client de l'API REST de Syncthing, dans la console seulement (homelab#471).

Réglages lus dans l'environnement de la console (fichier `syncthing.env` à côté du compose, jamais dans
`GALADRIEL_DATA`, que Galadriel lit aussi) :

- `GALADRIEL_SYNCTHING_URL` : adresse de l'API vue de la console, `http://galadriel-syncthing:8384` sur le réseau du
  compose (la clé ne quitte pas l'hôte) ;
- `GALADRIEL_SYNCTHING_API_KEY` : la clé ; le conteneur syncthing reçoit la même par `STGUIAPIKEY` ;
- `GALADRIEL_SYNCTHING_INBOX` : où Syncthing voit `GALADRIEL_DATA/inbox`, `/var/syncthing/inbox` par défaut ;
- `GALADRIEL_SYNCTHING_INSTANCES` : où Syncthing voit `GALADRIEL_DATA/instances`, `/var/syncthing/instances` par
  défaut ; il n'y partage que la bibliothèque d'une instance qui a un PC GalWin (homelab#508).

Endpoints utilisés (documentation officielle, `/rest/config/*` depuis 1.12, vérifiés dans le code de la 2.x) : voir
`docs/syncthing.md`. Bibliothèque standard seulement : pas de dépendance de plus dans l'image.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

TIMEOUT = 10.0


class Unavailable(Exception):
    """Syncthing ne répond pas, ou répond 5xx : réessayer plus tard, sans rien conclure."""


class KeyRefused(Exception):
    """401 ou 403 : clé absente ou fausse. Rien ne passera avant que le réglage soit corrigé."""


class Rejected(Exception):
    """Syncthing refuse cette demande-là (4xx)."""


@dataclass(frozen=True)
class SyncthingSettings:
    url: str
    api_key: str
    inbox: str = "/var/syncthing/inbox"
    instances: str = "/var/syncthing/instances"

    @property
    def configured(self) -> bool:
        return bool(self.url and self.api_key)

    @classmethod
    def from_env(cls) -> SyncthingSettings:
        return cls(
            url=os.environ.get("GALADRIEL_SYNCTHING_URL", "").strip().rstrip("/"),
            api_key=os.environ.get("GALADRIEL_SYNCTHING_API_KEY", "").strip(),
            inbox=os.environ.get("GALADRIEL_SYNCTHING_INBOX", "/var/syncthing/inbox").strip().rstrip("/")
            or "/var/syncthing/inbox",
            instances=os.environ.get("GALADRIEL_SYNCTHING_INSTANCES", "/var/syncthing/instances").strip().rstrip("/")
            or "/var/syncthing/instances",
        )

    def public(self) -> dict:
        """Ce que la console montre : jamais la clé."""
        return {"url": self.url, "inbox": self.inbox, "instances": self.instances, "api_key": bool(self.api_key)}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # une redirection (vers HTTPS…) emporterait la clé ailleurs
        return None


class Client:
    def __init__(self, settings: SyncthingSettings, timeout: float = TIMEOUT):
        self.settings, self.timeout = settings, timeout
        self._opener = urllib.request.build_opener(_NoRedirect)

    def request(self, method: str, path: str, body=None, **params):
        url = self.settings.url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("X-API-Key", self.settings.api_key)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with self._opener.open(req, timeout=self.timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            detail = e.read(300).decode("utf-8", "replace").strip()
            if e.code in (401, 403):
                raise KeyRefused(f"clé de l'API refusée ({e.code})") from None
            if e.code >= 500 or e.code in (408, 429):
                raise Unavailable(f"Syncthing répond {e.code} : {detail}") from None
            if 300 <= e.code < 400:
                raise Unavailable(f"redirection refusée ({e.code}) : vérifier GALADRIEL_SYNCTHING_URL") from None
            raise Rejected(f"{e.code} {detail}") from None
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            raise Unavailable(f"Syncthing injoignable : {getattr(e, 'reason', e)}") from None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return raw.decode("utf-8", "replace")

    def get(self, path: str, **params):
        return self.request("GET", path, **params)

    def post(self, path: str, body):
        return self.request("POST", path, body)

    def patch(self, path: str, body):
        return self.request("PATCH", path, body)

    def delete(self, path: str):
        return self.request("DELETE", path)

    def delete_folder(self, folder_id: str):
        """L'identifiant d'un partage vient du téléphone : il est échappé."""
        return self.delete("/rest/config/folders/" + urllib.parse.quote(folder_id, safe=""))
