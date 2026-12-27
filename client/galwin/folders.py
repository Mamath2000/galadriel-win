"""Les dossiers de GalWin et le mode d'archive, changés après l'installation (Paramètres › Dossiers, homelab#517).

GalWin ne déplace aucune photo : l'utilisateur **copie** d'abord la bibliothèque ou l'archive dans son nouveau dossier,
GalWin vérifie que tout y est (chemin, taille, date), puis change de dossier ; l'ancien reste, à supprimer à la main.
Sans cette vérification, la publication suivante proposerait de supprimer du serveur les photos manquantes. Une photo
que l'index connaît mais qui n'est plus dans le dossier actuel (déplacée au lieu d'être copiée) est cherchée elle aussi.

L'atelier ne change que sans lot en cours, vers un dossier vide. GalWin y recopie lui-même ce qui reste (plan, copie des
personnes, marque de Syncthing) : un dossier vide ferait croire à Syncthing que tout a été supprimé, et le serveur
suivrait. Le dossier garde son identifiant, donc l'historique des suppressions (essayé avec deux vrais Syncthing).

Déroulé (`_switch`) : atelier en pause, moteur arrêté, copie, moteur relancé avec les nouveaux dossiers, dossiers
redéclarés **en pause** dans Syncthing, `config.json` écrit, et seulement alors la pause est levée. Un échec avant
l'écriture de `config.json` remet tout comme avant : Syncthing n'a rien pu échanger entre-temps.

Refusé pendant un export, une publication, un scan ou un envoi d'archive.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import sqlite3
import traceback
from pathlib import Path

import firstrun
import relink
import station as station_mod
from archive_sync import local_archive
from config import INSTANCE, Config, clean_path
from link import plural

TEMPORARY = (".tmp", "_exiftool_tmp")


class Folders:
    """`engine` et `services` : ceux du lanceur ; `local` : `launcher.LocalEngine`."""

    def __init__(self, home: Path, cfg: Config, engine, local, publisher, link, services) -> None:
        self.home, self.cfg, self.engine, self.local = home, cfg, engine, local
        self.publisher, self.link, self.services = publisher, link, services

    # --- état --------------------------------------------------------------------------------------------------------

    def current(self) -> dict[str, Path]:
        """Les dossiers en service, ceux par défaut d'une ancienne config compris."""
        return {
            "library": station_mod.library_path(self.home, self.cfg).resolve(),
            "inbox": (self.cfg.inbox_path() or self.home / "data" / "inbox" / INSTANCE).resolve(),
            "atelier": station_mod.atelier_path(self.home, self.cfg).resolve(),
            "archive": local_archive(self.home, self.cfg).resolve(),
        }

    def status(self) -> dict:
        return {
            **{key: str(path) for key, path in self.current().items()},
            "archive_mode": self.cfg.archive_mode,
            "paired": self._paired(),
        }

    def _paired(self) -> bool:
        return station_mod.Pairing.load(self.home) is not None and station_mod.load_token(self.home) is not None

    # --- changement --------------------------------------------------------------------------------------------------

    def save(self, values: dict, confirmed: bool = False) -> dict:
        """`{"ok", "message", "errors", "confirm"}`, sans exception. `confirm` : ce qu'il faut savoir avant ; rien n'est
        fait tant que la demande ne revient pas avec `confirmed`."""
        if not self.engine.installed:
            return answer(False, "GalWin n'est pas encore installé.")
        if not self.link.lock.acquire(blocking=False):
            return refused("la liaison au serveur est en train de changer")
        held, archive = False, None
        try:
            held = self.publisher.hold("Les dossiers de GalWin sont en train de changer.")
            if not held:
                return refused("une publication est en cours")
            sync = self.services.archive
            if sync is not None:
                if not sync.passing.acquire(timeout=3):
                    return refused("un envoi de l'archive au serveur est en cours")
                archive = sync
            return self._save(values, confirmed)
        except (Exception, SystemExit) as e:  # la fenêtre reçoit toujours la raison, le journal aussi
            print("Dossiers : échec, anciens réglages gardés", flush=True)
            traceback.print_exc()
            return answer(False, f"Les anciens réglages sont gardés : {e}")
        finally:
            if archive is not None:
                archive.passing.release()
            if held:
                self.publisher.release()
            self.link.lock.release()
            self.services.start_archive()  # sans effet si l'envoi tourne déjà

    def _save(self, values: dict, confirmed: bool) -> dict:
        now, mode = self.current(), values.get("archive_mode")
        errors = firstrun.check(values, self.home, now)
        if mode == "remote" and self.cfg.archive_mode != "remote" and not self._paired():
            errors["archive_mode"] = "Reliez d'abord ce PC à un serveur (Paramètres › Serveur)."
        if errors:
            return answer(False, errors=errors)
        wanted = {key: clean_path(str(values[key])).resolve() for key in firstrun.FOLDERS}
        moved = {key for key in firstrun.FOLDERS if wanted[key] != now[key]}
        if not moved and mode == self.cfg.archive_mode:
            return answer(True, "Rien n'a changé.")
        if reason := self._busy(moved):
            return refused(reason)
        if errors := self._incomplete(moved, now, wanted):
            return answer(False, errors=errors)
        if not confirmed and (notes := self._notes(moved, now, mode)):
            return answer(False, confirm=notes)
        if reason := self._busy(moved):  # la vérification d'une grosse bibliothèque est longue
            return refused(reason)
        problem = self._switch(moved, now, wanted, mode)
        print(f"Dossiers : {', '.join(f'{k} {v}' for k, v in wanted.items())}, archive {mode}", flush=True)
        left = [str(now[key]) for key in firstrun.FOLDERS if key in moved]
        message = "Réglages enregistrés."
        if left:
            message += " GalWin ne se sert plus de : " + ", ".join(left) + ". Rien n'y a été supprimé."
        return answer(True, f"{message} {problem}".strip())

    def _busy(self, moved: set[str]) -> str:
        """Ce qui empêche un changement en ce moment ; vide si rien."""
        try:
            if self.local.running():
                return "un export est en cours"
            if self.local.get("/api/library/scan").get("running"):
                return "un scan de la bibliothèque est en cours"
        except Exception as e:  # noqa: BLE001 - dans le doute, on refuse
            return f"le moteur local ne répond pas ({e})"
        return self.link.folders_busy() if moved & {"library", "atelier"} else ""

    def _incomplete(self, moved: set[str], now: dict[str, Path], wanted: dict[str, Path]) -> dict[str, str]:
        """Les nouveaux dossiers auxquels il manque quelque chose, par champ."""
        errors = {}
        if "library" in moved:
            photos = {**indexed(self.home), **listing(now["library"])}
            if missing := lacking(photos, now["library"], wanted["library"]):
                errors["library"] = incomplete(missing, "la bibliothèque actuelle")
        if "archive" in moved:
            if not now["archive"].is_dir():
                errors["archive"] = "L'archive actuelle est introuvable (disque absent ?) : impossible de vérifier."
            elif missing := lacking(listing(now["archive"]), now["archive"], wanted["archive"]):
                errors["archive"] = incomplete(missing, "l'archive actuelle")
        if "atelier" in moved:
            if n := len(open_lots(now["atelier"])):
                errors["atelier"] = f"{plural(n, 'lot')} en cours dans l'atelier : à exporter ou à vider d'abord."
            elif not now["atelier"].is_dir() and self._paired():
                errors["atelier"] = "L'atelier actuel est introuvable (disque absent ?)."
        return errors

    def _notes(self, moved: set[str], now: dict[str, Path], mode: str) -> list[str]:
        notes = []
        before = self.cfg.archive_mode
        if mode == "remote" and before != "remote":
            n = len(listing(now["archive"]))
            already = f", y compris {plural(n, 'fichier')} déjà dans l'archive" if n else ""
            notes.append(
                f"Les originaux{already}, seront retirés de ce PC dès que le serveur les aura reçus et vérifiés."
            )
        elif before == "remote" and mode != "remote":
            notes.append(
                "Les originaux déjà envoyés restent sur le serveur seul : ils ne reviendront pas sur ce PC. Seuls les "
                "prochains y seront gardés."
            )
        if "inbox" in moved:
            waiting = [rel for rel in listing(now["inbox"]) if not any(p.startswith(".") for p in rel.split("/"))]
            if waiting:
                notes.append(
                    f"L'ancienne boîte d'arrivée contient encore {plural(len(waiting), 'fichier')} : GalWin n'y "
                    "regardera plus. Déplacez dans la nouvelle ce qui reste à trier."
                )
        return notes

    def _switch(self, moved: set[str], now: dict[str, Path], wanted: dict[str, Path], mode: str) -> str:
        """Le changement lui-même. Lève en cas d'échec, tout étant remis comme avant ; rend ce qui reste à dire une fois
        les nouveaux réglages retenus (vide si tout va)."""
        cfg, before = self.cfg, dataclasses.replace(self.cfg)
        made: list[Path] = []  # ce que GalWin a mis dans les nouveaux dossiers, à retirer en cas d'échec

        def between() -> None:
            """Moteur arrêté, atelier en pause : plus rien n'écrit dans les dossiers."""
            for key in moved:
                wanted[key].mkdir(parents=True, exist_ok=True)
            if "atelier" in moved:
                copy_atelier(now["atelier"], wanted["atelier"], made)
            marker = wanted["library"] / ".stfolder"
            if "library" in moved and shared and not marker.exists():
                made.append(marker)  # sans elle, Syncthing refuse le dossier ; son contenu vient d'être vérifié
                marker.mkdir()
            for key, path in wanted.items():  # les quatre : un dossier par défaut dépend de celui des autres
                setattr(cfg, key, str(path))

        with station_mod.STATE_LOCK:  # l'appairage relu en tâche de fond ne redéclare rien pendant ce temps
            shared = bool(moved & {"library", "atelier"}) and station_mod.Pairing.load(self.home) is not None
            try:
                if shared:
                    self.link.pause_atelier()
                if moved:
                    self.engine.restart(between)
                cfg.archive_mode = mode
                if shared:
                    self.link.declare_folders(pause_atelier=True)
                cfg.save(self.home)
            except (Exception, SystemExit):
                self._restore(before, made, bool(moved), shared)
                raise
            if mode != before.archive_mode or "archive" in moved:
                self.services.stop_archive()  # relancé par `save` avec les nouveaux réglages
            if shared:
                try:
                    self.link.resume_atelier()
                except Exception as e:  # noqa: BLE001 - les réglages sont retenus, le prochain lancement la reprend
                    print(f"Dossiers : synchro de l'atelier non reprise ({e})", flush=True)
                    return "La synchro de l'atelier n'a pas repris : fermez GalWin et rouvrez-le."
        return ""

    def _restore(self, before: Config, made: list[Path], restart: bool, shared: bool) -> None:
        """Comme avant l'essai. L'erreur utile est celle de l'essai : ici, elles vont dans le journal."""
        for f in dataclasses.fields(self.cfg):
            setattr(self.cfg, f.name, getattr(before, f.name))
        if restart:
            try:
                self.engine.restart()
            except (Exception, SystemExit) as e:
                print(f"Dossiers : moteur non relancé après l'échec ({type(e).__name__} : {e})", flush=True)
        for path in made:
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        if shared:
            try:
                self.link.declare_folders()
            except Exception as e:  # noqa: BLE001 - refait au prochain lancement
                print(f"Dossiers : Syncthing non remis en service ({e})", flush=True)


# --- contenu des dossiers --------------------------------------------------------------------------------------------


def listing(root: Path) -> dict[str, tuple[int, int]]:
    """Tous les fichiers sous `root` (`{chemin relatif: (taille, mtime_ns)}`), cachés compris (identité des dossiers,
    corbeille), sauf ceux de Syncthing et de Windows, et les temporaires."""
    out: dict[str, tuple[int, int]] = {}
    todo = [root] if root.is_dir() else []
    while todo:
        with os.scandir(todo.pop()) as entries:
            for e in entries:
                if e.is_dir(follow_symlinks=False):
                    if e.name not in relink.SKIP_DIRS:
                        todo.append(Path(e.path))
                elif e.is_file() and e.name not in relink.SKIP_NAMES and not e.name.endswith(TEMPORARY):
                    st = e.stat()
                    out[Path(e.path).relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns)
    return out


def indexed(home: Path) -> dict[str, tuple[int, int]]:
    """Les photos que connaît l'index du moteur local."""
    db = relink.state_path(home) / "galadriel.db"
    if not db.is_file():
        return {}
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    try:
        return {rel: (size, mtime) for rel, size, mtime in con.execute("SELECT rel_path, size, mtime_ns FROM photo")}
    finally:
        con.close()


def same(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] == b[0] and abs(a[1] - b[1]) <= relink.TOLERANCE_NS


def lacking(wanted: dict[str, tuple[int, int]], old: Path, new: Path) -> list[str]:
    """Les fichiers de `wanted` (relevés dans `old`) absents de `new`, ou différents."""
    have = listing(new)

    def reread(root: Path, rel: str, known: tuple[int, int]) -> tuple[int, int]:
        """Windows : la taille lue en parcourant un dossier peut être périmée pour un fichier à plusieurs liens."""
        try:
            st = (root / rel).stat()
        except OSError:
            return known
        return st.st_size, st.st_mtime_ns

    return sorted(
        rel
        for rel, sig in wanted.items()
        if rel not in have or not (same(sig, have[rel]) or same(reread(old, rel, sig), reread(new, rel, have[rel])))
    )


def open_lots(atelier: Path) -> list[str]:
    """Les lots qui ont encore des fichiers."""
    if not atelier.is_dir():
        return []
    lots = (d for d in atelier.iterdir() if d.is_dir() and not d.name.startswith("."))
    return sorted(d.name for d in lots if any(p.is_file() for p in d.rglob("*")))


def copy_atelier(old: Path, new: Path, made: list[Path]) -> None:
    """Ce qui reste d'un atelier sans lot, vers un dossier vide ; `made` reçoit ce qui y est mis, au fur et à mesure."""
    if lots := open_lots(old):  # arrivé juste avant la pause
        raise OSError(f"un lot vient d'arriver dans l'atelier ({lots[0]})")
    if any(new.iterdir()):
        raise OSError(f"le nouvel atelier n'est plus vide ({new})")
    made += [new / relink.PLAN, new / ".personnes"]  # le moteur peut les y créer lui-même
    if not old.is_dir():
        return
    for item in old.iterdir():
        if item.name == ".stversions":
            continue
        made.append(new / item.name)
        if item.is_dir():
            shutil.copytree(item, new / item.name)
        else:
            shutil.copy2(item, new / item.name)
    before, after = relink.atelier_files(old), relink.atelier_files(new)
    if before.keys() != after.keys() or any(before[rel][0] != after[rel][0] for rel in before):
        raise OSError("la copie de l'atelier est incomplète")


# --- réponses --------------------------------------------------------------------------------------------------------


def incomplete(missing: list[str], what: str) -> str:
    n = len(missing)
    verb = "manquent ou diffèrent" if n > 1 else "manque ou diffère"
    return (
        f"{plural(n, 'fichier')} de {what} y {verb} (« {missing[0]} »). Copiez-y d'abord tout le contenu, dossiers "
        "cachés compris, puis recommencez."
    )


def answer(ok: bool, message: str = "", errors: dict | None = None, confirm: list[str] | None = None) -> dict:
    return {"ok": ok, "message": message, "errors": errors or {}, "confirm": confirm or []}


def refused(reason: str) -> dict:
    return answer(False, f"Impossible pour l'instant : {reason}. Réessayez ensuite.")
