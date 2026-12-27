"""Publication de la bibliothèque vers le serveur (homelab#508, G4) : le bouton « Publier » de GalWin.

Le dossier de la bibliothèque est partagé avec le serveur par Syncthing, en **envoi seul** sur le PC (réception seule
sur le serveur), et reste **en pause** hors publication : ce que l'on fait dans GalWin ne part que quand on le décide.
Une publication enchaîne :

1. le serveur est-il en sauvegarde ? (`backup_in_progress` de `GET /api/sync/station`) : si oui, rien ne part ;
2. le moteur local écrit l'identité de chaque dossier et note l'état de la bibliothèque (`publish/prepare`) ;
   si le PC vient d'être relié (homelab#518), le serveur range d'abord dans sa corbeille ce que le PC n'a plus ou a
   changé pendant la coupure, Syncthing ayant perdu l'historique des suppressions ;
3. Syncthing reprend le dossier, le relit et l'envoie ; on attend que le serveur ait tout (100 %), puis **pause** ;
4. le serveur range ce qu'il a reçu (`POST /api/library/scan`, jeton du poste) et refait ses miniatures ;
5. le moteur local note la publication (`publish/done`) : l'aperçu suivant repart de là.

Une sauvegarde qui commence pendant l'envoi fait refuser le scan (503) : la publication est à relancer, rien n'est
perdu (l'aperçu montre encore les changements). La pause est remise quoi qu'il arrive, et à chaque lancement.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

import station as station_mod
from config import Config

POLL = 2.0
STALL = 15 * 60  # secondes sans progrès avant d'abandonner l'envoi
SCAN_TRIES = 60  # scan déjà en cours sur le serveur : nouvel essai toutes les 10 s, 10 minutes


class Postponed(Exception):
    """Publication impossible pour l'instant (sauvegarde, serveur injoignable…) : message pour l'utilisateur."""


class Publisher:
    """Une publication à la fois ; `status()` pour la fenêtre, `run()` pour la ligne de commande."""

    def __init__(self, home: Path, cfg: Config, st, engine: Callable[[str], dict]) -> None:
        """`st` : le Syncthing du PC (ou None) ; `engine(chemin)` : un POST au moteur local, avec sa session."""
        self.home, self.cfg, self.st, self.engine = home, cfg, st, engine
        self._lock = threading.Lock()
        self._state = {"running": False, "step": "", "progress": None, "ok": None, "message": ""}
        self._held = ""  # pourquoi aucune publication ne part (on délie le PC, on change ses dossiers)

    def hold(self, why: str = "Ce PC est en train d'être délié du serveur.") -> bool:
        """Bloque toute publication le temps de délier le PC ou de changer ses dossiers ; faux si une est en cours."""
        with self._lock:
            if self._state["running"]:
                return False
            self._held = why
            return True

    def release(self) -> None:
        with self._lock:
            self._held = ""

    def status(self) -> dict:
        with self._lock:
            return dict(self._state)

    def _set(self, **values) -> None:
        with self._lock:
            self._state.update(values)

    def start(self) -> dict:
        """Lance la publication en tâche de fond (sans effet si elle tourne déjà) ; rend l'état."""
        with self._lock:
            if self._state["running"]:
                return dict(self._state)
            if self._held:
                return {**self._state, "ok": False, "message": self._held}
            self._state.update(running=True, step="", progress=None, ok=None, message="")
        threading.Thread(target=self._run, name="publication", daemon=True).start()
        return self.status()

    def run(self) -> dict:
        with self._lock:
            if self._state["running"]:
                return {"ok": False, "message": "Une publication est déjà en cours."}
            if self._held:
                return {"ok": False, "message": self._held}
            self._state.update(running=True)
        return self._run()

    def _run(self) -> dict:
        try:
            message = self._publish()
            out = {"ok": True, "message": message}
        except Postponed as e:
            out = {"ok": False, "message": str(e)}
        except Exception as e:  # noqa: BLE001 - la fenêtre reçoit toujours une réponse
            out = {"ok": False, "message": f"Publication interrompue ({type(e).__name__} : {e})."}
        self._set(running=False, step="", progress=None, **out)
        return out

    # --- déroulé -----------------------------------------------------------------------------------------------------
    def _publish(self) -> str:
        pairing = station_mod.Pairing.load(self.home)
        api = station_mod.station_api(self.home, self.cfg)
        if pairing is None or api is None:
            raise Postponed("Ce PC n'est pas encore relié au serveur (appairage à faire).")
        if not pairing.library_id:
            raise Postponed(
                "Le serveur ne propose pas encore la publication : relancer GalWin pour relire l'appairage."
            )
        if self.st is None or not self.st.running:
            raise Postponed("Syncthing n'est pas lancé sur ce PC : relancer GalWin.")
        self._set(step="check")
        try:
            info = api.get("/api/sync/station")
        except station_mod.Revoked:
            raise Postponed("Le serveur ne reconnaît plus ce PC : refaire l'appairage.") from None
        except (station_mod.Unreachable, station_mod.Refused):
            raise Postponed("Serveur injoignable pour l'instant : réessayer plus tard.") from None
        if info.get("backup_in_progress"):
            raise Postponed("Le serveur fait sa sauvegarde : publication reportée, réessayer dans quelques minutes.")

        self._set(step="prepare")
        preview = self.engine("/api/library/publish/prepare")
        self._put_aside(api, preview.get("aside") or {})
        self._set(step="send", progress=0.0)
        self._send(pairing)
        self._set(step="scan", progress=None)
        self._scan(api)
        self._set(step="done")
        self.engine("/api/library/publish/done")
        return summary(preview)

    def _put_aside(self, api: station_mod.StationApi, files: dict) -> None:
        """Première publication après une liaison : ces fichiers vont dans la corbeille du serveur (30 jours). Un
        fichier qui n'est plus tel que le serveur l'avait listé reste : Syncthing en gardera alors les deux versions."""
        if not files:
            return
        try:
            status, body = api.post("/api/sync/station/aside", {"library": files})
        except station_mod.Unreachable as e:
            why = "il fait sa sauvegarde" if "backup_in_progress" in str(e) else "il est injoignable"
            raise Postponed(f"Le serveur ne peut pas recevoir la publication, {why} : réessayer plus tard.") from None
        if status != 200:
            raise Postponed(f"Le serveur refuse de préparer la publication ({body.get('detail', status)}).")

    def _send(self, p: station_mod.Pairing) -> None:
        """Reprise du dossier, envoi complet, pause remise quoi qu'il arrive."""
        st, lid, server = self.st, p.library_id, p.server_device_id
        started = time.monotonic()
        try:
            st.set_paused(lid, False)
            try:
                st.rescan(lid)
            except Exception:  # noqa: BLE001 - la reprise relit le dossier de toute façon
                pass
            last, last_change, idle = None, time.monotonic(), 0
            while True:
                time.sleep(POLL)
                folder = st.folder_status(lid)
                state = folder.get("state")
                done = st.completion(lid, server) if st.connected(server) else None
                if done is not None:
                    self._set(progress=round(done, 1))
                # le premier relevé d'une grosse bibliothèque est long : la lecture qui avance compte comme progrès
                seen = (state, done, folder.get("globalBytes"), folder.get("inSyncBytes"))
                if seen != last:
                    last, last_change = seen, time.monotonic()
                # trois relevés de suite à 100 %, dossier au repos : le serveur a tout
                idle = idle + 1 if state == "idle" and done is not None and done >= 100 else 0
                if idle >= 3 and time.monotonic() - started > 3 * POLL:
                    return
                if time.monotonic() - last_change > STALL:
                    who = "le serveur ne répond pas" if done is None else f"envoi bloqué à {done:.0f} %"
                    raise Postponed(f"Publication interrompue : {who}. Réessayer plus tard ; rien n'est perdu.")
        finally:
            st.set_paused(lid, True)

    def _scan(self, api: station_mod.StationApi) -> None:
        for _ in range(SCAN_TRIES):
            try:
                status, body = api.post("/api/library/scan", {})
            except station_mod.Unreachable as e:
                if "backup_in_progress" in str(e):
                    raise Postponed(
                        "Photos envoyées, mais le serveur vient de commencer sa sauvegarde : il les rangera à la "
                        "prochaine publication. Relancer « Publier » dans quelques minutes."
                    ) from None
                raise Postponed(
                    "Photos envoyées ; serveur injoignable pour les ranger : relancer « Publier »."
                ) from None
            if status == 202:
                return
            if status != 409:
                raise Postponed(f"Photos envoyées ; le serveur refuse de les ranger ({body.get('detail', status)}).")
            time.sleep(10)  # un scan, ou une exécution, est déjà en cours sur le serveur
        raise Postponed("Photos envoyées ; le serveur est occupé : relancer « Publier » plus tard pour les ranger.")


def summary(preview: dict) -> str:
    parts = []
    for key, word in (("added", "ajoutée"), ("modified", "modifiée"), ("deleted", "supprimée"), ("moved", "renommée")):
        if n := preview.get(key):
            parts.append(f"{n} photo{'s' if n > 1 else ''} {word}{'s' if n > 1 else ''}")
    if n := len(preview.get("renamed") or []):
        parts.append(f"{n} dossier{'s' if n > 1 else ''} renommé{'s' if n > 1 else ''}")
    done = ", ".join(parts) if parts else "rien de neuf"
    return f"Publication terminée ({done}). Le serveur met à jour ses miniatures."
