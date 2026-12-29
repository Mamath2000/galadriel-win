"""Publication de la bibliothèque vers le serveur (homelab#508, G4) : le bouton « Publier » de GalWin.

Le dossier de la bibliothèque est partagé avec le serveur par Syncthing, en **envoi seul** sur le PC (réception seule
sur le serveur), et reste **en pause** hors publication : ce que l'on fait dans GalWin ne part que quand on le décide.
Une publication enchaîne :

1. le serveur est-il en sauvegarde ? (`backup_in_progress` de `GET /api/sync/station`) : si oui, rien ne part ;
2. le moteur local écrit l'identité de chaque dossier et note l'état de la bibliothèque (`publish/prepare`) ;
   si le PC vient d'être relié (homelab#518), le serveur range d'abord dans sa corbeille ce que le PC n'a plus ou a
   changé pendant la coupure, Syncthing ayant perdu l'historique des suppressions ;
3. Syncthing reprend le dossier, le relit et l'envoie ; on attend que le serveur n'ait plus rien à recevoir, puis
   **pause**. Un envoi qui n'avance plus est montré au bout d'une minute (`stuck`, homelab#537) : ce qui attend, et
   pourquoi, d'après le serveur ; rien n'est annulé sur le serveur, c'est au propriétaire de décider ;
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
ALERT = 60  # secondes sans progrès avant de montrer ce qui attend, et pourquoi
ASK = 15  # secondes entre deux demandes au serveur pendant ce temps
NAMES = 20  # éléments nommés à l'écran
SCAN_TRIES = 60  # scan déjà en cours sur le serveur : nouvel essai toutes les 10 s, 10 minutes


class Postponed(Exception):
    """Publication impossible pour l'instant (sauvegarde, serveur injoignable…) : message pour l'utilisateur."""


class Publisher:
    """Une publication à la fois ; `status()` pour la fenêtre, `run()` pour la ligne de commande."""

    def __init__(self, home: Path, cfg: Config, st, engine: Callable[[str], dict]) -> None:
        """`st` : le Syncthing du PC (ou None) ; `engine(chemin)` : un POST au moteur local, avec sa session."""
        self.home, self.cfg, self.st, self.engine = home, cfg, st, engine
        self._lock = threading.Lock()
        self._state = {"running": False, "step": "", "progress": None, "stuck": None, "ok": None, "message": ""}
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
            self._state.update(running=True, step="", progress=None, stuck=None, ok=None, message="")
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
        self._set(running=False, step="", progress=None, stuck=None, **out)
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
        self._set(step="send", progress=None)
        self._send(api, pairing)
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

    def _send(self, api: station_mod.StationApi, p: station_mod.Pairing) -> None:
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
            read, asked = False, 0.0  # `read` : dossier relu ; avant, Syncthing compare l'état d'avant la pause
            while True:
                time.sleep(POLL)
                folder = st.folder_status(lid)
                state = folder.get("state")
                read = read or state == "idle"
                online = st.connected(server)
                done, left = st.completion(lid, server)
                if online and read:
                    self._set(progress=shown(done, left))
                # le premier relevé d'une grosse bibliothèque est long : la lecture qui avance compte comme progrès
                seen = (state, online, done, left, folder.get("globalBytes"), folder.get("inSyncBytes"))
                if seen != last:
                    last, last_change = seen, time.monotonic()
                    self._set(stuck=None)
                # trois relevés de suite sans rien en attente, dossier au repos : le serveur a tout
                idle = idle + 1 if state == "idle" and online and left == 0 else 0
                if idle >= 3 and time.monotonic() - started > 3 * POLL:
                    return
                now = time.monotonic()
                quiet = now - last_change
                if quiet > STALL:
                    raise Postponed(gave_up(self._stuck(api, lid, server, online, left)))
                reading = str(state).startswith("scan")  # longue relecture du disque : pas un envoi bloqué
                due = self.status()["stuck"] is None or now - asked >= ASK
                if quiet >= ALERT and idle == 0 and not reading and due:
                    self._set(stuck=self._stuck(api, lid, server, online, left))
                    asked = time.monotonic()
        finally:
            st.set_paused(lid, True)

    def _stuck(self, api: station_mod.StationApi, lid: str, server: str, online: bool, left: int) -> dict:
        """L'envoi n'avance plus : combien d'éléments attendent, les premiers noms (d'après le Syncthing du PC), et les
        causes que donne le serveur, en phrases à montrer telles quelles."""
        try:
            names = self.st.first_needed(lid, server, NAMES) if left else []
        except Exception:  # noqa: BLE001 - le nombre suffit
            names = []
        try:
            problem = (api.get("/api/sync/station", timeout=10).get("station") or {}).get("library_problem")
            causes = explain(problem or {})
        except (station_mod.Revoked, station_mod.Unreachable, station_mod.Refused):
            causes = ["Le serveur est injoignable pour l'instant."]
        if not online and not causes:
            causes = ["Le Syncthing du serveur n'est pas connecté à ce PC."]
        return {"waiting": left, "names": names, "causes": causes}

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


def shown(done: float, left: int) -> float:
    """L'avancement à montrer : 100 seulement si le serveur n'attend plus rien, jamais par arrondi."""
    return 100.0 if left == 0 else min(int(done * 10) / 10, 99.9)


REFUSED = {
    "denied": "il n'a pas le droit d'écrire dans des dossiers de sa bibliothèque : corriger leur propriétaire et leurs "
    "droits sur le serveur",
    "full": "son disque est plein",
    "read_only": "son disque est en lecture seule",
    "other": "ses écritures échouent, voir l'erreur dans l'interface de Syncthing",
}


def explain(problem: dict) -> list[str]:
    """`library_problem` du serveur en phrases ; vide s'il ne signale rien, ou s'il est trop ancien pour le dire."""
    out = []
    n, cause = int(problem.get("errors") or 0), problem.get("cause")
    if cause == "stopped":
        out.append("Syncthing a arrêté la bibliothèque sur le serveur : voir l'erreur dans son interface.")
    elif cause:
        many = f"{n} éléments" if n > 1 else "un élément"
        out.append(f"Le serveur n'arrive pas à enregistrer {many} : {REFUSED.get(cause, REFUSED['other'])}.")
    parts = []
    if n := int(problem.get("deleted") or 0):
        parts.append(f"{n} élément{'s supprimés' if n > 1 else ' supprimé'}")
    if n := int(problem.get("changed") or 0):
        parts.append(f"{n} fichier{'s ajoutés ou modifiés' if n > 1 else ' ajouté ou modifié'}")
    if parts:
        out.append(
            f"La bibliothèque du serveur a été changée directement sur le serveur ({', '.join(parts)}), et Syncthing "
            "garde ces changements. Pour la remettre comme sur ce PC : « Annuler les modifications locales » dans "
            "l'interface de Syncthing du serveur, ce qui y efface aussi les fichiers ajoutés."
        )
    return out


def gave_up(stuck: dict) -> str:
    n, names = stuck["waiting"], stuck["names"][:5]
    what = "le serveur ne répond pas"
    if n:
        what = f"le serveur n'a pas reçu {n} éléments" if n > 1 else "le serveur n'a pas reçu un élément"
        if names:
            what += f" ({', '.join(names)}{'…' if n > len(names) else ''})"
    return " ".join([f"Publication interrompue : {what}.", *stuck["causes"], "Réessayer plus tard ; rien n'est perdu."])


def summary(preview: dict) -> str:
    parts = []
    for key, word in (("added", "ajoutée"), ("modified", "modifiée"), ("deleted", "supprimée"), ("moved", "renommée")):
        if n := preview.get(key):
            parts.append(f"{n} photo{'s' if n > 1 else ''} {word}{'s' if n > 1 else ''}")
    if n := len(preview.get("renamed") or []):
        parts.append(f"{n} dossier{'s' if n > 1 else ''} renommé{'s' if n > 1 else ''}")
    done = ", ".join(parts) if parts else "rien de neuf"
    return f"Publication terminée ({done}). Le serveur met à jour ses miniatures."
