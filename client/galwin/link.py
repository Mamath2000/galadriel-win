"""Le PC et le serveur vus de la fenêtre (Paramètres › Serveur) : état de l'appairage et appairage par un bouton,
sans `config.json` ni ligne de commande à écrire.

L'adresse du serveur et l'identifiant sont enregistrés dans `config.json` une fois l'appairage réussi ; le mot de
passe sert le temps de l'appel et n'est jamais gardé (comme `station.py pair`). Syncthing est lancé s'il ne l'était
pas (PC encore jamais appairé), puis le serveur et ses dossiers y sont déclarés, la bibliothèque en pause.
"""

from __future__ import annotations

import dataclasses
import threading
from pathlib import Path

import station as station_mod
from common import find_syncthing
from config import Config


def clean_url(raw: str) -> str | None:
    """`gal.exemple.org/` → `https://gal.exemple.org` ; None si ce n'est pas une adresse web."""
    url = (raw or "").strip().rstrip("/")
    if not url:
        return None
    if "://" not in url:
        url = "https://" + url
    scheme, _, rest = url.partition("://")
    if scheme.lower() not in ("http", "https") or not rest or " " in rest:
        return None
    return f"{scheme.lower()}://{rest}"


class Link:
    """Tient le Syncthing du PC (None tant que le PC n'est pas appairé) ; `on_started` reçoit celui lancé ici."""

    def __init__(self, home: Path, cfg: Config, st, on_started=None) -> None:
        self.home, self.cfg, self.st = home, cfg, st
        self.on_started = on_started
        self.lock = threading.Lock()

    def status(self) -> dict:
        pairing = station_mod.Pairing.load(self.home)
        paired = pairing is not None and station_mod.load_token(self.home) is not None
        connected = None
        if paired and self.st is not None and self.st.running:
            try:
                connected = bool(self.st.connected(pairing.server_device_id))
            except Exception:  # noqa: BLE001 - état seulement
                connected = None
        return {
            "paired": paired,
            "remote_url": self.cfg.remote_url or "",
            "remote_user": self.cfg.remote_user or "",
            "station_name": station_mod.station_name(self.cfg),
            "connected": connected,
        }

    def inbox(self) -> dict | None:
        """Où en sont les photos des téléphones (homelab#514) : sur le serveur (`station.server_inbox`), puis `sending`,
        les fichiers de l'atelier que ce PC doit encore recevoir. None si le PC n'est pas relié."""
        pairing = station_mod.Pairing.load(self.home)
        if pairing is None or station_mod.load_token(self.home) is None:
            return None
        sending = 0
        if self.st is not None and self.st.running:
            try:
                sending = int(self.st.folder_status(pairing.folder_id).get("needFiles") or 0)
            except Exception:  # noqa: BLE001 - état seulement
                sending = 0
        return {**station_mod.server_inbox(self.home, self.cfg), "sending": sending}

    def shares(self, method: str, path: str, body: object | None = None) -> dict:
        """L'écran Partages (homelab#519) : les partages sont ceux du serveur (`station.shares_call`)."""
        return station_mod.shares_call(self.home, self.cfg, str(method).upper(), str(path), body)

    def pair(self, url: str, user: str, password: str, replace: bool = False) -> dict:
        """`{"ok", "message", "code"}`, sans exception ; `code` `station_exists` : un autre PC est déjà relié."""
        base = clean_url(url)
        user = (user or "").strip()
        if base is None:
            return answer(False, "Adresse du serveur invalide (exemple : https://photos.exemple.org).")
        if not user or not password:
            return answer(False, "Identifiant et mot de passe du serveur, s'il vous plaît.")
        if not self.lock.acquire(blocking=False):
            return answer(False, "Un appairage est déjà en cours.")
        try:
            return self._pair(base, user, password, replace)
        finally:
            password = ""
            self.lock.release()

    def _pair(self, base: str, user: str, password: str, replace: bool) -> dict:
        trial = dataclasses.replace(self.cfg, remote_url=base, remote_user=user)
        st, started = self.st, False
        if st is None or not st.running:
            if not find_syncthing():
                return answer(False, "Syncthing est introuvable sur ce PC (python client/poc/fetch_tools.py).")
            from syncthing import Syncthing, SyncthingError

            st = Syncthing(self.home)
            try:
                st.start()
            except (SyncthingError, OSError) as e:
                st.stop()
                return answer(False, f"Syncthing n'a pas démarré ({e}).")
            started = True
        try:
            p = station_mod.pair(
                self.home, trial, st.my_id(), name=station_mod.station_name(trial), replace=replace, password=password
            )
            station_mod.configure(st, self.home, trial, p)
        except station_mod.Refused as e:
            if started:
                st.stop()
            hint = station_mod.PAIR_HINTS.get(e.code)
            return answer(False, f"Appairage refusé : {hint or e}.", e.code)
        except station_mod.Unreachable as e:
            if started:
                st.stop()
            return answer(False, f"Serveur injoignable : vérifier l'adresse ({e}).")
        self.cfg.remote_url, self.cfg.remote_user = base, user
        self.cfg.save(self.home)
        station_mod.forget_old_secret(self.home)
        if started:
            self.st = st
            if self.on_started:
                self.on_started(st)
        threading.Thread(target=station_mod.process_now, args=(self.home, self.cfg), daemon=True).start()
        return answer(True, "Ce PC est relié au serveur.")

    def stop(self) -> None:
        if self.st is not None:
            self.st.stop()


def answer(ok: bool, message: str, code: str = "") -> dict:
    return {"ok": ok, "message": message, "code": code}
