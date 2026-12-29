"""Personnes sur les photos de l'atelier : cherchées toutes seules à l'arrivée, corrigées dans Retoucher.

Une photo de l'atelier est une ligne de `photo` dont `atelier` donne la clé (`<lot>/<nom>`). Ses visages rejoignent les
mêmes groupes que ceux de la bibliothèque. Rien n'est écrit dans ses fichiers : à l'export, les noms confirmés des
visages gardés par le cadre deviennent des tags du fichier final, et la ligne suit la photo dans la bibliothèque
(`exported`), rattachements compris.

« Ne pas identifier » (`skip`) est retenu par photo, et par lot (`<lot>/`) pour le proposer aux groupes suivants. Tout
est dans la base des visages : `plan.json` et les JSON des photos, partagés avec le serveur, n'en savent rien.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

import cv2
import numpy as np
from sqlalchemy import select

from ..atelier.files import Atelier, PhotoEntry, PhotoFile, PhotoState
from ..atelier.previews import Previews
from ..db.models import Photo
from ..images import RAW_EXTS
from . import engine

if TYPE_CHECKING:
    from .service import Job, People

log = logging.getLogger("galadriel.people")

BATCH = 40  # photos entre deux regroupements : les noms proposés apparaissent au fur et à mesure
RETRY = 60  # secondes avant de retenter seul après un échec (modèles non téléchargés…)
Box = tuple[float, float, float, float]


def placed(box: Box, data: PhotoFile) -> Box | None:
    """Cadre d'un visage dans l'image finale (recadrée, tournée, retournée) ; None si le recadrage l'a coupé : son
    centre n'y est plus."""
    x, y, w, h = box
    pts = np.array([(x + w / 2, y + h / 2), (x, y), (x + w, y), (x + w, y + h), (x, y + h)], np.float32)
    if data.corners:
        unit = np.array([(0, 0), (1, 0), (1, 1), (0, 1)], np.float32)
        matrix = cv2.getPerspectiveTransform(np.array(data.corners, np.float32), unit)
        pts = cv2.perspectiveTransform(pts[None], matrix)[0]
    u, v = pts[:, 0], pts[:, 1]
    if not (0 <= u[0] <= 1 and 0 <= v[0] <= 1):
        return None
    u, v = {0: (u, v), 90: (1 - v, u), 180: (1 - u, 1 - v), 270: (v, 1 - u)}[data.rotate % 360]
    if data.flip:
        u = 1 - u
    u, v = np.clip(u, 0, 1), np.clip(v, 0, 1)
    return float(u.min()), float(v.min()), float(np.ptp(u)), float(np.ptp(v))


def _source(e: PhotoEntry) -> Path:
    """Image analysée : le JPEG s'il y en a un, même si c'est le RAW qui sera développé (même cadrage)."""
    return e.jpeg or e.source_file


def _checked(e: PhotoEntry) -> str:
    """Ce qui a été analysé : le fichier, et le sens donné à la photo (un visage couché n'est pas reconnu)."""
    size, mtime = e.stamps.get(_source(e).name, (0, 0))
    return f"{size}:{mtime}:{e.data.rotate}"


class AtelierPeople:
    def __init__(self, people: People, atelier: Atelier, previews: Previews):
        self.people, self.atelier, self.previews = people, atelier, previews
        self.store = people.store
        self._lock = threading.Lock()
        self._first: list[str] = []  # photos affichées, à analyser avant les autres
        self._again = False  # demandé pendant une autre analyse
        self._paused = False  # arrêtée par l'utilisateur
        self._bad: dict[str, str] = {}  # clé -> `_checked` d'une photo illisible : pas retentée en boucle
        self._failed_at = 0.0
        self._error: str | None = None

    # --- photos de l'atelier ---

    def _entries(self) -> dict[str, PhotoEntry]:
        out: dict[str, PhotoEntry] = {}
        for lot in self.atelier.lots():
            try:
                out.update((e.key, e) for e in self.atelier.photos(lot))
            except (ValueError, FileNotFoundError):  # nom inutilisable, dossier disparu
                continue
        return out

    def _wanted(self, c: sqlite3.Connection, entries: dict[str, PhotoEntry]) -> dict[str, PhotoEntry]:
        skip = {r["key"] for r in c.execute("SELECT key FROM skip")}
        return {
            k: e
            for k, e in entries.items()
            if k not in skip and e.data.state != PhotoState.DISCARDED and not e.is_video
        }

    def _todo(self) -> list[PhotoEntry]:
        """Photos à analyser, celles qu'on regarde d'abord."""
        entries = self._entries()
        if not entries:
            return []
        with self.store.tx() as c:
            wanted = self._wanted(c, entries)
            known = {
                r["atelier"]: r["checked"] for r in c.execute("SELECT atelier, checked FROM photo WHERE atelier <> ''")
            }
        todo = [e for k, e in wanted.items() if _checked(e) not in (known.get(k), self._bad.get(k))]
        with self._lock:
            rank = {k: i for i, k in enumerate(self._first)}
        return sorted(todo, key=lambda e: rank.get(e.key, len(rank)))

    def sync(self, c: sqlite3.Connection) -> None:
        """Photos sorties de l'atelier (archivées) ou mises de côté : leurs visages ne sont plus montrés ; reprises,
        elles sont reconnues à leur image."""
        entries = self._entries()
        wanted = self._wanted(c, entries)
        gone = [
            (r["id"],)
            for r in c.execute("SELECT id, atelier FROM photo WHERE atelier <> ''")
            if r["atelier"] not in wanted
        ]
        c.executemany("UPDATE photo SET atelier = NULL, missing = 1 WHERE id = ?", gone)
        if entries:  # atelier absent (disque débranché) : on ne conclut rien
            here = {*entries, *(f"{e.lot}/" for e in entries.values())}
            old = [(r["key"],) for r in c.execute("SELECT key FROM skip") if r["key"] not in here]
            c.executemany("DELETE FROM skip WHERE key = ?", old)

    # --- analyse en tâche de fond ---

    def wake(self, first: str | None = None, *, asked: bool = False) -> None:
        """Analyse ce qui ne l'est pas encore dans l'atelier ; ne fait rien s'il n'y a rien. `asked` : demandé par
        l'utilisateur, donc même après un arrêt ou un échec."""
        if asked:
            self._paused, self._failed_at, self._error = False, 0.0, None
        if first is not None:
            with self._lock:
                self._first = [first, *(k for k in self._first if k != first)][:50]
        if self._paused or time.monotonic() - self._failed_at < RETRY and self._failed_at:
            return
        p = self.people
        if p.job.running:
            self._again = True
            return
        if self._todo() and not p.start_atelier():
            self._again = True

    def pause(self) -> None:
        self._paused = True

    def yield_to(self) -> None:
        self._again = False

    def resume_after(self) -> None:
        self._again = True

    def after_job(self) -> None:
        """Une analyse vient de finir : celle de l'atelier attendait peut-être."""
        if self._again:
            self._again = False
            self.wake()

    def run(self, job: Job, stop: threading.Event) -> None:
        """Corps de la tâche de fond (`People._work`)."""
        p = self.people
        with self.store.tx() as c:
            self.sync(c)
        net = None
        fresh = 0

        def group() -> None:
            nonlocal fresh
            with self.store.tx() as c:
                p.group(c)
            fresh = 0

        try:
            while not stop.is_set() and (todo := self._todo()):
                job.total = job.done + len(todo)
                for e in todo:
                    if stop.is_set():
                        break
                    try:
                        if not (known := self._recover(e)) and net is None:
                            job.phase = "models"
                            net = engine.load(p.models)
                        job.phase = "analyze"
                        if not known:
                            job.faces += self._analyze(net, e)
                    except engine.ModelError:
                        raise
                    except Exception as err:  # noqa: BLE001 - photo illisible : signalée, l'analyse continue
                        log.warning("visages : %s non analysée (%s)", e.key, err)
                        self._bad[e.key] = _checked(e)
                        job.failed.append(f"{e.key} : {err}")
                    job.done += 1
                    fresh += 1
                    with self._lock:
                        urgent = e.key in self._first
                        self._first = [k for k in self._first if k != e.key]
                        behind = bool(self._first)
                    if urgent or fresh >= BATCH:
                        group()
                    if behind:
                        break  # une photo vient d'être ouverte : elle passe devant
        except Exception as err:
            self._failed_at, self._error = time.monotonic(), str(err)
            raise
        finally:
            if fresh:
                group()

    def _recover(self, e: PhotoEntry) -> bool:
        """Photo déjà analysée qu'on avait perdue de vue (mise de côté puis reprise, lot renommé) : même image, même
        sens. Vrai aussi si elle est à jour."""
        checked = _checked(e)
        with self.store.tx() as c:
            row = c.execute("SELECT checked FROM photo WHERE atelier = ?", (e.key,)).fetchone()
            if row is not None:
                return row["checked"] == checked
            if c.execute("SELECT 1 FROM photo WHERE missing = 1 AND atelier IS NULL LIMIT 1").fetchone() is None:
                return False
        src = _source(e)
        sig, orientation = engine.fingerprint(src)
        with self.store.tx() as c:
            row = c.execute(
                "SELECT id FROM photo WHERE sig = ? AND orientation = ? AND missing = 1 AND checked LIKE ? LIMIT 1",
                (sig, orientation, f"%:%:{e.data.rotate}"),
            ).fetchone()
            if row is None:
                return False
            c.execute(
                "UPDATE photo SET pid = 0, rel = ?, atelier = ?, checked = ?, missing = 0, refused = NULL WHERE id = ?",
                (src.name, e.key, checked, row["id"]),
            )
        return True

    def _analyze(self, net: engine.Engine, e: PhotoEntry) -> int:
        src = _source(e)
        checked = _checked(e)
        size, mtime = e.stamps.get(src.name, (0, 0))
        sig, orientation = engine.fingerprint(src)
        path = src
        if src.suffix.lower() in RAW_EXTS:  # l'aperçu développé, que Retoucher demandera de toute façon
            path, _ = self.previews.image(e.id, src, e.data.raw)
        found = net.faces(path, e.data.rotate)
        values = (src.name, size, mtime, sig, orientation, checked)
        with self.store.tx() as c:
            if c.execute("SELECT 1 FROM skip WHERE key = ?", (e.key,)).fetchone():
                return 0  # refusé pendant l'analyse
            row = c.execute("SELECT id FROM photo WHERE atelier = ?", (e.key,)).fetchone()
            if row is None:
                photo = c.execute(
                    "INSERT INTO photo (rel, size, mtime_ns, sig, orientation, checked, pid, atelier)"
                    " VALUES (?,?,?,?,?,?,0,?)",
                    (*values, e.key),
                ).lastrowid
            else:
                photo = row["id"]
                c.execute(
                    "UPDATE photo SET rel=?, size=?, mtime_ns=?, sig=?, orientation=?, checked=? WHERE id = ?",
                    (*values, photo),
                )
            crops = self.people.keep_faces(c, photo, found)
        self.people.save_crops(crops)
        return len(found)

    # --- identifier ou non ---

    def identifies(self, lot: str) -> bool:
        """Dernier choix fait dans ce lot : proposé au groupe suivant."""
        if not self.store.path.is_file():
            return True
        with self.store.tx() as c:
            return c.execute("SELECT 1 FROM skip WHERE key = ?", (f"{lot}/",)).fetchone() is None

    def choose(self, entries: Iterable[PhotoEntry], on: bool) -> None:
        """Choix de la boîte de départ pour les photos d'un groupe. Non : leurs visages sont oubliés."""
        entries = list(entries)
        if on and not self.store.path.is_file():
            return self.wake(asked=True)
        keys = [(k,) for k in {*(e.key for e in entries), *(f"{e.lot}/" for e in entries)}]
        with self.store.tx() as c:
            if on:
                c.executemany("DELETE FROM skip WHERE key = ?", keys)
            else:
                c.executemany("INSERT OR IGNORE INTO skip VALUES (?)", keys)
                self._forget(c, [e.key for e in entries])
        if on:
            self.wake(asked=True)
        self.people.backup.soon()

    def _forget(self, c: sqlite3.Connection, keys: list[str]) -> None:
        faces = []
        for k in keys:
            row = c.execute("SELECT id FROM photo WHERE atelier = ?", (k,)).fetchone()
            if row is not None:
                faces += [r["id"] for r in c.execute("SELECT id FROM face WHERE photo = ?", (row["id"],))]
                c.execute("DELETE FROM photo WHERE id = ?", (row["id"],))
        if faces:
            self.people.drop_faces(c, faces)
            self.store.forget_actions(c)
            self.people.settle(c)

    # --- une photo, dans Retoucher ---

    def look(self, e: PhotoEntry) -> dict:
        """Visages d'une photo et ce qu'on sait d'eux. `status` : `done`, `waiting` (analyse en cours ou à venir),
        `off` (ne pas identifier), `error`. Une photo qu'on regarde passe devant les autres."""
        checked = _checked(e)
        with self.store.tx() as c:
            off = c.execute("SELECT 1 FROM skip WHERE key = ?", (e.key,)).fetchone() is not None
            row = c.execute("SELECT id, checked FROM photo WHERE atelier = ?", (e.key,)).fetchone()
            faces = [] if row is None else self._faces(c, row["id"])
            grouped = all(f["excluded"] or f["group"] for f in faces)
        out = {"status": "done", "error": None, "rotate": e.data.rotate, "faces": faces}
        if off:
            return {**out, "status": "off", "faces": []}
        if row is not None and row["checked"] == checked and grouped:
            return out
        if self._bad.get(e.key) == checked:
            return {**out, "status": "error", "error": "photo illisible"}
        if e.data.state == PhotoState.DISCARDED:
            return out
        self.wake(e.key)
        if self._error and not self.people.job.running:
            return {**out, "status": "error", "error": self._error}
        return {**out, "status": "waiting"}

    @staticmethod
    def _faces(c: sqlite3.Connection, photo: int) -> list[dict]:
        rows = c.execute(
            "SELECT f.id, f.x, f.y, f.w, f.h, f.excluded, f.grp, f.vector, g.state, n.id who, n.name FROM face f"
            " LEFT JOIN grp g ON g.id = f.grp LEFT JOIN person n ON n.id = coalesce(g.person, g.guess)"
            " WHERE f.photo = ? AND f.excluded <> 2 ORDER BY f.x",  # 2 : détection coupée
            (photo,),
        ).fetchall()
        twice = AtelierPeople._twice(c, rows)
        return [
            {
                "id": r["id"],
                "box": [r["x"], r["y"], r["w"], r["h"]],
                "excluded": bool(r["excluded"]),
                "group": r["grp"],
                "state": None if r["id"] in twice else r["state"] or ("guess" if r["who"] else None),
                "person": {"id": r["who"], "name": r["name"]} if r["who"] and r["id"] not in twice else None,
            }
            for r in rows
        ]

    @staticmethod
    def _twice(c: sqlite3.Connection, rows: list[sqlite3.Row]) -> set[int]:
        """Visages dont le nom proposé est déjà celui d'un autre visage de la photo : un grand groupe garde sa personne
        même si quelques-unes de ses photos la montrent déjà. Le visage confirmé, sinon sûr, sinon le plus ressemblant
        la garde ; un nom confirmé n'est jamais retiré."""
        by_person: dict[int, list[sqlite3.Row]] = defaultdict(list)
        for r in rows:
            if r["who"]:
                by_person[r["who"]].append(r)
        out: set[int] = set()
        for who, same in by_person.items():
            if len(same) < 2:
                continue
            known = c.execute(
                "SELECT f.vector FROM face f JOIN grp g ON g.id = f.grp WHERE g.person = ? AND g.state = 'confirmed'",
                (who,),
            ).fetchall()
            mean = np.sum([np.frombuffer(k["vector"], np.float32) for k in known], axis=0) if known else None

            def rank(r: sqlite3.Row, mean=mean) -> tuple[int, float]:
                near = float(np.frombuffer(r["vector"], np.float32) @ mean) if mean is not None else 0.0
                return ("confirmed", "auto", None).index(r["state"]), -near

            keep = min(same, key=rank)["id"]
            out |= {r["id"] for r in same if r["id"] != keep and r["state"] != "confirmed"}
        return out

    def detect(self, e: PhotoEntry) -> dict:
        """« Détecter sur cette photo » : même si son groupe n'est pas identifié, ou pour chercher de nouveau."""
        self._bad.pop(e.key, None)
        with self.store.tx() as c:
            c.execute("DELETE FROM skip WHERE key = ?", (e.key,))
            c.execute("UPDATE photo SET checked = '' WHERE atelier = ?", (e.key,))
        self.wake(e.key, asked=True)
        return self.look(e)

    # --- export ---

    def names(self, entries: Iterable[PhotoEntry]) -> dict[str, list[str]]:
        """Identifiant de photo -> noms confirmés de ses visages, sauf ceux que le recadrage a coupés."""
        data = {e.key: e for e in entries}
        if not data or not self.store.path.is_file():
            return {}
        out: dict[str, list[str]] = defaultdict(list)
        with self.store.tx() as c:
            for r in c.execute(
                "SELECT p.atelier, f.x, f.y, f.w, f.h, n.name FROM photo p JOIN face f ON f.photo = p.id"
                " JOIN grp g ON g.id = f.grp JOIN person n ON n.id = g.person"
                " WHERE p.atelier <> '' AND g.state = 'confirmed' ORDER BY n.key"
            ):
                e = data.get(r["atelier"])
                if e and r["name"] not in out[e.id] and placed((r["x"], r["y"], r["w"], r["h"]), e.data):
                    out[e.id].append(r["name"])
        return dict(out)

    def exported(self, e: PhotoEntry, dest: Path, names: list[str]) -> None:
        """La photo est dans la bibliothèque (`dest`, déjà indexée) : ses visages l'y suivent, replacés dans l'image
        finale. `names` : tags écrits d'après eux, et donc retirés si on les détache un jour."""
        if not self.store.path.is_file():
            return
        with self.store.tx() as c:
            if c.execute("SELECT 1 FROM photo WHERE atelier = ?", (e.key,)).fetchone() is None:
                return
        p = self.people
        rel = dest.relative_to(p.library).as_posix()
        st = dest.stat()
        sig, orientation = engine.fingerprint(dest)
        with p.db.session() as s:
            pid = s.scalar(select(Photo.id).where(Photo.rel_path == rel))
        with self.store.tx() as c:
            row = c.execute("SELECT id FROM photo WHERE atelier = ?", (e.key,)).fetchone()
            if row is None:
                return
            photo, cut = row["id"], []
            for f in c.execute("SELECT id, x, y, w, h FROM face WHERE photo = ?", (photo,)).fetchall():
                if (box := placed((f["x"], f["y"], f["w"], f["h"]), e.data)) is None:
                    cut.append(f["id"])
                else:
                    c.execute("UPDATE face SET x = ?, y = ?, w = ?, h = ? WHERE id = ?", (*box, f["id"]))
            p.drop_faces(c, cut)
            c.execute(
                "UPDATE photo SET atelier = NULL, pid = ?, rel = ?, size = ?, mtime_ns = ?, sig = ?, orientation = ?,"
                " checked = ?, missing = ? WHERE id = ?",
                (pid or 0, rel, st.st_size, st.st_mtime_ns, sig, orientation, f"{st.st_size}:{st.st_mtime_ns}",
                 0 if pid else 1, photo),
            )  # fmt: skip
            c.executemany("INSERT OR IGNORE INTO written VALUES (?, ?)", [(photo, n) for n in names])
            if cut:
                p.settle(c)
        p.backup.soon()
