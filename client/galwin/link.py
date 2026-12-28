"""Le PC et le serveur vus de la fenêtre (Paramètres › Serveur) : état de l'appairage et appairage par un bouton,
sans `config.json` ni ligne de commande à écrire.

L'adresse du serveur et l'identifiant sont enregistrés dans `config.json` une fois l'appairage réussi ; le mot de
passe sert le temps de l'appel et n'est jamais gardé (comme `station.py pair`). Avec la double authentification
(homelab#419), la fenêtre demande ensuite le code : la session du propriétaire l'attend en mémoire, 10 minutes au plus
(`station.OwnerSession`). Syncthing est lancé s'il ne l'était pas (PC encore jamais appairé), puis le serveur et ses
dossiers y sont déclarés, la bibliothèque en pause.

**Délier** (homelab#518) : l'inverse, sans relancer GalWin ni supprimer une photo. `unlink_check` dit si tout est
synchronisé ; `unlink` refuse sinon. Quand le serveur ne répond pas, rien ne peut être vérifié : c'est possible quand
même, sur demande explicite (`force`). Ce que le PC connaît du serveur est noté d'abord (`relink.py`), pour que rien ne
revienne quand on le reliera.
"""

from __future__ import annotations

import dataclasses
import threading
import time
from pathlib import Path

import archive_sync
import relink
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


PROBE_EVERY = 15.0  # secondes entre deux questions au serveur pour savoir s'il répond
SETTLE = 20.0  # secondes laissées à Syncthing pour finir ce qu'il vient de voir, avant de dire « pas à jour »


class Link:
    """Tient le Syncthing du PC (None tant que le PC n'est pas appairé) ; `on_started` reçoit celui lancé ici.

    Pour délier : `publisher` (`publish.Publisher`), `engine` (`launcher.LocalEngine`) et `services`
    (`launcher.Services`, l'envoi de l'archive)."""

    def __init__(
        self, home: Path, cfg: Config, st, on_started=None, *, publisher=None, engine=None, services=None
    ) -> None:
        self.home, self.cfg, self.st = home, cfg, st
        self.on_started = on_started
        self.publisher, self.engine, self.services = publisher, engine, services
        self.lock = threading.Lock()
        # session du propriétaire qui attend son code, ou la décision de remplacer un PC (homelab#419)
        self._session: station_mod.OwnerSession | None = None
        self._expiry: threading.Timer | None = None
        self._problem, self._probed, self._probing = "", 0.0, threading.Lock()

    # --- état --------------------------------------------------------------------------------------------------------

    def problem(self) -> str:
        """Ce qui empêche de joindre le serveur, à montrer tel quel ; vide si tout va, si le PC n'est pas relié, ou tant
        qu'on ne sait pas. Relevé en tâche de fond : la fenêtre n'attend jamais le réseau."""
        if station_mod.Pairing.load(self.home) is None:
            self._problem, self._probed = "", 0.0
            return ""
        if time.monotonic() - self._probed > PROBE_EVERY and self._probing.acquire(blocking=False):
            threading.Thread(target=self._probe, name="serveur", daemon=True).start()
        return self._problem

    def _probe(self) -> None:
        try:
            self._problem = station_mod.server_problem(self.home, self.cfg)
            self._probed = time.monotonic()
        finally:
            self._probing.release()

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
            "problem": self.problem() if paired else "",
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

    def pair(self, url: str, user: str, password: str, replace: bool = False, code: str = "") -> dict:
        """`{"ok", "message", "code"}`, sans exception ; `code` rendu : `station_exists` (un autre PC est déjà relié) ou
        `code_required` (rappeler avec le code de la double authentification, homelab#419). La même demande, faite dans
        les 10 minutes, reprend la même session : un code ne sert qu'une fois."""
        base = clean_url(url)
        user = (user or "").strip()
        if base is None:
            return answer(False, "Adresse du serveur invalide (exemple : https://photos.exemple.org).")
        if not user or not password:
            return answer(False, "Identifiant et mot de passe du serveur, s'il vous plaît.")
        if not self.lock.acquire(blocking=False):
            return answer(False, "Un appairage est déjà en cours.")
        self._problem, self._probed = "", 0.0
        try:
            return self._pair(base, user, password, replace, (code or "").strip())
        finally:
            password = code = ""
            self.lock.release()

    def cancel_pair(self) -> dict:
        """La fenêtre renonce au code ou au remplacement : la session est fermée."""
        if not self.lock.acquire(blocking=False):
            return answer(False, "Un appairage est en cours.")
        try:
            self._drop_session()
        finally:
            self.lock.release()
        return answer(True, "")

    def _keep(self, session: station_mod.OwnerSession) -> None:
        """Garde la session jusqu'à la réponse de la fenêtre ; elle se ferme seule à son terme."""
        if self._session is not session:
            self._drop_session()
        if self._expiry is not None:
            self._expiry.cancel()
        self._session = session
        self._expiry = threading.Timer(max(0.0, session.ends - time.monotonic()), self._expire, args=(session,))
        self._expiry.daemon = True
        self._expiry.start()

    def _expire(self, session: station_mod.OwnerSession) -> None:
        with self.lock:
            if self._session is not session:
                return
            if not session.expired:  # réveil un peu en avance (horloge de Windows) : attendre la fin, sans l'oublier
                self._keep(session)
                return
            self._session = self._expiry = None
        session.close()

    def _drop_session(self) -> None:
        session, self._session = self._session, None
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None
        if session is not None:
            session.close()

    def _sign_in(self, trial: Config, password: str, code: str) -> station_mod.OwnerSession | dict:
        """La session du propriétaire, code compris ; ou la réponse à montrer si le code manque ou est faux. Rien n'est
        lancé sur ce PC pendant qu'on l'attend."""
        session = self._session
        if session is not None and (
            session.expired
            or (session.base, session.user) != (trial.remote_url, trial.remote_user)
            or (session.step == "totp" and not code)  # recommencé depuis le mot de passe
        ):
            self._drop_session()
            session = None
        if session is None:
            if code:
                raise station_mod.Refused(401, "login_expired")
            session = station_mod.OwnerSession(trial, password)
        if session.step == "totp" and code:
            try:
                session.code(code)
            except station_mod.Refused as e:
                if e.code not in ("invalid_code", "too_many_attempts", "two_factor_unreadable"):
                    self._drop_session()
                    raise
                return answer(False, f"Refusé : {station_mod.PAIR_HINTS[e.code]}.", "code_required")
        if session.step == "totp":
            self._keep(session)
            return answer(False, "", "code_required")
        return session

    def _pair(self, base: str, user: str, password: str, replace: bool, code: str) -> dict:
        trial = dataclasses.replace(self.cfg, remote_url=base, remote_user=user)
        try:
            session = self._sign_in(trial, password, code)
        except (station_mod.Refused, station_mod.Unreachable, OSError, TypeError, ValueError) as e:
            return self._refused(e)
        if isinstance(session, dict):
            return session
        done = self._pair_with(session, trial, password, replace)
        if session.factor and not session.expired and done["code"] in ("station_exists", "invalid_password"):
            self._keep(session)
        else:
            self._drop_session()
            session.close()  # déjà fait par l'appairage s'il a réussi
        return done

    @staticmethod
    def _refused(e: Exception) -> dict:
        if isinstance(e, station_mod.Refused):
            return answer(False, f"Appairage refusé : {station_mod.PAIR_HINTS.get(e.code) or e}.", e.code)
        if isinstance(e, station_mod.Unreachable):
            if "backup_in_progress" in str(e):
                return answer(False, f"Appairage refusé : {station_mod.PAIR_HINTS['backup_in_progress']}.")
            return answer(False, f"Serveur injoignable : vérifier l'adresse ({e}).")
        return answer(False, f"Liaison interrompue ({type(e).__name__} : {e}). Réessayer.")

    def _pair_with(self, session: station_mod.OwnerSession, trial: Config, password: str, replace: bool) -> dict:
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
            if station_mod.Pairing.load(self.home) is None:
                relink.clean(st)
            p = station_mod.pair(
                self.home,
                trial,
                st.my_id(),
                name=station_mod.station_name(trial),
                replace=replace,
                password=password,
                session=session,
                resume=relink.resume,
            )
            station_mod.configure(st, self.home, trial, p)
        except (
            station_mod.Refused,
            station_mod.Unreachable,
            OSError,  # Syncthing, disque, réponse inattendue
            KeyError,
            TypeError,
            ValueError,
        ) as e:
            if started:
                st.stop()
            return self._refused(e)
        self.cfg.remote_url, self.cfg.remote_user = trial.remote_url, trial.remote_user
        self.cfg.save(self.home)
        station_mod.forget_old_secret(self.home)
        if started:
            self.st = st
            if self.on_started:
                self.on_started(st)
        threading.Thread(target=station_mod.process_now, args=(self.home, self.cfg), daemon=True).start()
        return answer(True, "Ce PC est relié au serveur.")

    # --- délier (homelab#518) ----------------------------------------------------------------------------------------

    def unlink_check(self) -> dict:
        """Peut-on délier ce PC ? `state` : `ready` ; `busy` (quelque chose tourne, `missing` dit quoi) ; `pending`
        (tout n'est pas synchronisé) ; `unverified` (le serveur ne répond pas : possible avec `force`, `reason` et ce
        qui manque sont à montrer). `notes` : ce qu'il faut savoir avant de confirmer."""
        out: dict = {"state": "ready", "reason": "", "missing": [], "notes": []}
        try:
            self._check(out)
        except Exception as e:  # noqa: BLE001 - la fenêtre reçoit toujours une réponse ; dans le doute, on refuse
            out.update(state="busy", missing=[f"état illisible ({type(e).__name__} : {e})"])
        return out

    def _check(self, out: dict) -> None:
        missing, notes = out["missing"], out["notes"]
        pairing = station_mod.Pairing.load(self.home)
        if pairing is None:
            out.update(state="busy", missing=["ce PC n'est pas relié à un serveur"])
            return
        archive = self.services.archive if self.services is not None else None
        running = []
        if self.publisher is not None and self.publisher.status()["running"]:
            running.append("une publication est en cours")
        if self.engine is not None and self.engine.running():
            running.append("un export est en cours")
        if self.st is None or not self.st.running:
            running.append("Syncthing n'est pas lancé sur ce PC : fermer GalWin et le rouvrir")
        if not station_mod.atelier_path(self.home, self.cfg).is_dir():
            running.append("le dossier de l'atelier est introuvable (disque absent ?)")
        if running:
            out.update(state="busy", missing=running)
            return

        # ce que ce PC sait seul
        if self.engine is not None and self.engine.get("/api/library/publish").get("pending"):
            missing.append("la bibliothèque a des changements à publier")
        if archive is not None:
            if n := archive.pending():
                missing.append(f"{plural(n, 'fichier')} de l'archive à envoyer (une passe par minute)")
            if n := archive.conflicts():
                notes.append(
                    f"{plural(n, 'fichier')} de l'archive : le serveur a un autre contenu sous le même nom. La copie "
                    "de ce PC reste sur ce PC."
                )
        if self.cfg.archive_mode == "remote":
            notes.append(
                "L'archive est gardée sur le serveur seul : les originaux déjà envoyés ne sont pas sur ce PC, et il "
                "n'y accédera plus."
            )

        # ce que dit le serveur
        api = station_mod.station_api(self.home, self.cfg)
        info: dict = {}
        try:
            if api is None:
                raise station_mod.Revoked("jeton du poste absent ou illisible")
            info = api.get("/api/sync/station", timeout=15)
        except station_mod.Revoked:
            out["reason"] = "Le serveur ne reconnaît plus ce PC."
        except (station_mod.Unreachable, station_mod.Refused):
            out["reason"] = "Le serveur est injoignable."
        if info.get("backup_in_progress"):
            out.update(state="busy", missing=["le serveur fait sa sauvegarde, réessayer dans quelques minutes"])
            return
        if (info.get("transfer") or {}).get("running"):
            out.update(state="busy", missing=["le serveur envoie des photos dans l'atelier"])
            return
        if waiting := sum(int((info.get("inbox") or {}).get(k) or 0) for k in ("waiting", "receiving")):
            notes.append(
                f"{plural(waiting, 'photo')} des téléphones en attente sur le serveur : elles y restent, et arriveront "
                "quand un PC sera relié."
            )

        atelier = self._atelier_pending(pairing, wait=not out["reason"])
        if not out["reason"] and not self.st.connected(pairing.server_device_id):
            out["reason"] = "Le serveur répond, mais sa synchro est injoignable."
        if atelier:
            missing.append(atelier)
        if out["reason"]:
            out["state"] = "unverified"
        elif missing:
            out["state"] = "pending"

    def _atelier_pending(self, p: station_mod.Pairing, wait: bool) -> str:
        """Ce que l'atelier a encore à envoyer ou à recevoir ; vide si les deux côtés sont à jour."""
        if not any(f["id"] == p.folder_id for f in self.st.folders()):
            return ""
        self.st.rescan(p.folder_id, timeout=600)  # une suppression toute fraîche doit être vue
        end = time.monotonic() + (SETTLE if wait else 0)
        while True:
            status = self.st.folder_status(p.folder_id)
            receive = int(status.get("needFiles") or 0) + int(status.get("needDeletes") or 0)
            send = len(relink.unsent(self.st, p))
            if status.get("state") == "idle" and not receive and not send:
                return ""
            if time.monotonic() >= end:
                break
            time.sleep(1)
        parts = []
        if send:
            parts.append(f"{plural(send, 'fichier')} à envoyer au serveur")
        if receive:
            parts.append(f"{plural(receive, 'fichier')} à recevoir")
        return "l'atelier n'est pas à jour : " + (", ".join(parts) or "lecture en cours")

    def unlink(self, force: bool = False) -> dict:
        """« Délier ce PC » : `{"ok", "message", "code"}`, sans exception. `force` : aussi quand le serveur ne répond
        pas (`code` `unverified`), jamais quand il répond et que tout n'est pas synchronisé (`pending`)."""
        if not self.lock.acquire(blocking=False):
            return answer(False, "Une liaison est déjà en cours.")
        held = False
        try:
            if self.publisher is not None:
                held = self.publisher.hold()
                if not held:
                    return answer(False, "Impossible pour l'instant : une publication est en cours.", "busy")
            return self._unlink(force)
        except Exception as e:  # noqa: BLE001 - la fenêtre reçoit toujours une réponse
            return answer(False, f"Le PC n'a pas pu être délié ({type(e).__name__} : {e}).")
        finally:
            if held:
                self.publisher.release()
            self._probed = 0.0
            self.lock.release()

    def _unlink(self, force: bool) -> dict:
        state = self.unlink_check()
        what = " ; ".join(state["missing"])
        if state["state"] in ("busy", "pending"):
            return answer(False, f"Impossible pour l'instant : {what}.", state["state"])
        if state["state"] == "unverified" and not force:
            return answer(False, state["reason"], "unverified")
        pairing = station_mod.Pairing.load(self.home)
        api = station_mod.station_api(self.home, self.cfg)
        assert pairing is not None
        archive = self.services.archive if self.services is not None else None
        # une passe qui attend un serveur muet finit d'elle-même en une minute
        if archive is not None and not archive.passing.acquire(timeout=75):
            return answer(False, "L'envoi de l'archive est en cours : réessayer dans une minute.", "busy")
        try:
            removed = self._leave(pairing, api, force)
            if isinstance(removed, dict):
                return removed
            if self.services is not None:
                self.services.stop_archive()
            archive_sync.forget_server(self.home)
        finally:
            if archive is not None:
                archive.passing.release()
        self._forget_syncthing()
        if removed:
            return answer(True, "Ce PC n'est plus relié au serveur. Aucune photo n'a été supprimée.")
        return answer(
            True,
            "Ce PC n'est plus relié au serveur. Aucune photo n'a été supprimée. Le serveur n'a pas pu être prévenu : "
            "ce PC y reste déclaré jusqu'à ce qu'il soit relié de nouveau, ou remplacé par un autre.",
        )

    def _leave(self, p: station_mod.Pairing, api, force: bool) -> bool | dict:
        """Note ce que le PC connaît, puis se retire du serveur et efface l'appairage. Rend vrai si le serveur l'a
        retiré, faux s'il n'a pas pu être prévenu, ou une réponse de refus (rien n'est alors changé)."""
        atelier = station_mod.atelier_path(self.home, self.cfg)
        before = relink.atelier_files(atelier)
        shared = any(f["id"] == p.folder_id for f in self.st.folders())
        if shared:
            self.st.rescan(p.folder_id, timeout=600)
        pending = relink.unsent(self.st, p)
        if shared:
            self.st.set_paused(p.folder_id, True)  # plus rien n'arrive ni ne part : la note est exacte
        try:
            relink.remember(self.home, self.cfg, p, before, pending)
            reason = self._withdraw(api)
            if reason and not force:
                self._resume_folder(p, shared)
                return answer(False, reason, "unverified")
            station_mod.unpair(self.home)
        except Exception:
            self._resume_folder(p, shared)
            raise
        return not reason

    @staticmethod
    def _withdraw(api: station_mod.StationApi | None) -> str:
        """Retire le poste du serveur, ce qui révoque son jeton. Rend la raison d'un échec, vide si c'est fait."""
        if api is None:
            return "Le serveur ne reconnaît plus ce PC."
        try:
            status, body = api.send(
                lambda h: station_mod.json_request(api.base + "/api/sync/station", None, "DELETE", h), timeout=30
            )
        except station_mod.Unreachable as e:  # et `Revoked` : déjà retiré, ou serveur d'avant homelab#518
            if "backup_in_progress" in str(e):
                return "Le serveur fait sa sauvegarde : mieux vaut réessayer dans quelques minutes."
            return "Le serveur n'a pas pu retirer ce PC (injoignable, ou à mettre à jour)."
        return "" if status == 200 else f"Le serveur refuse de retirer ce PC ({body.get('detail', status)})."

    def _resume_folder(self, p: station_mod.Pairing, shared: bool) -> None:
        if shared:
            self.st.set_paused(p.folder_id, False)

    def _forget_syncthing(self) -> None:
        """Le PC n'est plus relié : dossiers et serveur retirés de Syncthing, qui s'arrête. Un échec ici ne change rien
        (`relink.clean` recommence à la prochaine liaison) ; les fichiers du disque ne sont jamais touchés."""
        st, self.st = self.st, None
        if self.publisher is not None:
            self.publisher.st = None
        try:
            relink.clean(st)
        except Exception as e:  # noqa: BLE001
            print(f"Synchro : dossiers non retirés de Syncthing ({e}), ce sera fait à la prochaine liaison", flush=True)
        st.stop()

    # --- dossiers changés (homelab#517, `folders.py`) ----------------------------------------------------------------

    def folders_busy(self) -> str:
        """Pourquoi les dossiers partagés ne peuvent pas changer de place maintenant ; vide si c'est possible, ou si le
        PC n'est pas relié."""
        pairing = station_mod.Pairing.load(self.home)
        if pairing is None:
            return ""
        if self.st is None or not self.st.running:
            return "Syncthing n'est pas lancé sur ce PC (fermer GalWin et le rouvrir)"
        end = time.monotonic() + SETTLE
        while True:
            status = self.st.folder_status(pairing.folder_id)
            waiting = int(status.get("needFiles") or 0) + int(status.get("needDeletes") or 0)
            if status.get("state") == "idle" and not waiting:
                return ""
            if time.monotonic() >= end:
                return "l'atelier est en cours de synchronisation avec le serveur"
            time.sleep(1)

    def pause_atelier(self) -> None:
        self.st.set_paused(self._pairing().folder_id, True)

    def resume_atelier(self) -> None:
        self.st.set_paused(self._pairing().folder_id, False)

    def declare_folders(self, pause_atelier: bool = False) -> None:
        """Les dossiers de `cfg` dans Syncthing, sous le même identifiant : l'historique des suppressions reste. Le
        nouvel atelier doit déjà contenir ce qu'avait l'ancien, sinon le serveur croirait que tout a été supprimé."""
        station_mod.configure(self.st, self.home, self.cfg, self._pairing(), pause_atelier=pause_atelier)

    def _pairing(self) -> station_mod.Pairing:
        pairing = station_mod.Pairing.load(self.home)
        if pairing is None:
            raise RuntimeError("ce PC n'est plus relié au serveur")
        return pairing

    def stop(self) -> None:
        self._drop_session()
        if self.st is not None:
            self.st.stop()


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n > 1 else ''}"


def answer(ok: bool, message: str, code: str = "") -> dict:
    return {"ok": ok, "message": message, "code": code}
