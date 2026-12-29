"""Empreintes calculées en tâche de fond, et photos de l'atelier qui ressemblent à une photo de la bibliothèque.

Le scan lance le calcul pour toute la bibliothèque : long la première fois (des dizaines de minutes), puis seulement les
photos nouvelles. Il se fait après le scan, hors du verrou d'écriture : on peut travailler pendant ce temps. Arrêté ou
interrompu, il reprend où il en était. Les photos de l'atelier passent devant.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
from sqlalchemy import func, select

from ..atelier.files import Atelier, PhotoEntry, PhotoState
from ..atelier.previews import Previews
from ..db import Database
from ..db.models import Favorite, Photo, PhotoTag
from ..people.engine import ModelError, fingerprint
from ..video import is_video
from . import engine
from .store import REFUSED, Store

log = logging.getLogger("galadriel.duplicates")

THRESHOLD = 0.40  # ressemblance à partir de laquelle l'atelier prévient ; l'écran Doublons peut demander plus
MAX_PAIRS = 100_000  # paires gardées, les plus ressemblantes : au-delà, la bibliothèque a un autre problème
SHOWN = 4  # photos de la bibliothèque montrées pour une photo de l'atelier
STALE = 20.0  # secondes entre deux relectures des empreintes de la bibliothèque pendant leur calcul


Known = tuple[list[tuple[int, str, str, str]], np.ndarray]


@dataclass
class Job:
    running: bool = False
    phase: str = "idle"  # models | atelier | library | done | error
    done: int = 0  # photos de la bibliothèque
    total: int = 0
    failed: int = 0
    stopped: bool = False
    error: str | None = None


class Duplicates:
    def __init__(self, db: Database, library: Path, folder: Path, models: Path, atelier: Atelier, previews: Previews):
        self.db, self.library, self.models = db, library, models
        self.atelier, self.previews = atelier, previews
        self.store = Store(folder / "prints.db")
        self.refused = Store(folder / "refused.db", REFUSED, reset=False)
        self.job = Job()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._closing = False
        self._want_library = False
        self._want_atelier = False
        # empreintes de la bibliothèque en mémoire : (identifiant, chemin, date, image), une ligne de matrice chacune
        self._matrix: Known | None = None
        self._pairs: tuple[Known, list[tuple[float, int, int]]] | None = None  # calculées pour cette matrice
        self._pairs_lock = threading.Lock()
        self._matrix_at = 0.0
        self._changed = True
        self._matrix_lock = threading.Lock()

    # --- cycle de vie ---

    def resume(self) -> None:
        """À l'ouverture du moteur local : termine un calcul interrompu. Le premier attend un scan."""
        self.wake(library=True)

    def after_scan(self) -> None:
        self.wake(library=True, first=True)

    def refresh(self) -> None:
        """Après un export ou une opération sur la bibliothèque : calcule ce qui manque, sauf si l'utilisateur a arrêté
        l'analyse."""
        self.wake(library=not self.job.stopped)

    def wake(self, *, library: bool = False, first: bool = False) -> None:
        """Calcule ce qui manque, dans l'atelier, et dans la bibliothèque si `library`. Rien tant qu'aucun scan n'a
        lancé le premier calcul (`first`) : il est long et télécharge le modèle."""
        if not first and not self.store.exists():
            return
        with self._lock:
            if self._closing:
                return
            self._want_atelier = True
            self._want_library = self._want_library or library
            if self.job.running:
                if library:  # un scan demandé juste après un arrêt : l'arrêt ne vaut plus
                    self._stop.clear()
                    self.job.stopped = False
                return
            self._stop.clear()
            self.job = Job(running=True)
            self._thread = threading.Thread(target=self._work, args=(self.job,), name="galadriel-prints", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """Arrête le calcul ; ce qui est fait est gardé, le reste attend le prochain scan ou le prochain lancement."""
        with self._lock:
            self._want_library = False
            if self.job.running:
                self.job.stopped = True
                self._stop.set()

    def close(self) -> None:
        with self._lock:
            self._closing = True
            self._stop.set()
        self.wait(30)

    def wait(self, timeout: float = 60) -> None:
        with self._lock:
            t = self._thread
        if t is not None:
            t.join(timeout)

    # --- calcul ---

    def _work(self, job: Job) -> None:
        net: list[engine.Engine] = []

        def vector(path: Path) -> np.ndarray | None:
            if not net:
                phase, job.phase = job.phase, "models"
                net.append(engine.load(self.models))
                job.phase = phase
            return net[0].vector(path)

        try:
            while True:
                with self._lock:
                    atelier, library = self._want_atelier, self._want_library
                    self._want_atelier = self._want_library = False
                    if self._stop.is_set() or not (atelier or library):
                        # sous le verrou : une demande arrivée après relance un fil
                        job.running, job.phase = False, "done"
                        return
                if atelier:
                    self._do_atelier(job, vector)
                if library:
                    self._do_library(job, vector)
        except Exception as e:  # noqa: BLE001 - l'erreur est montrée par l'interface
            log.exception("calcul des empreintes en échec")
            with self._lock:
                job.running, job.phase, job.error = False, "error", str(e) or type(e).__name__

    def _print(self, src: Path, seen: Path, vector: Callable[[Path], np.ndarray | None], job: Job) -> str | None:
        """Range l'empreinte de l'image `src`, lue dans `seen` ; rend sa clé. Une image déjà vue n'est pas recalculée.
        « » : image illisible, retentée si son fichier change ; None : disque absent ou fichier occupé, à retenter."""
        try:
            sig, orientation = fingerprint(src)
            sig = f"{sig}:{orientation}"
            with self.store.tx() as c:
                if c.execute("SELECT 1 FROM print WHERE sig = ?", (sig,)).fetchone():
                    return sig
            v = vector(seen)
        except ModelError:
            raise
        except Exception as e:  # noqa: BLE001 - photo illisible : signalée, le calcul continue
            log.warning("empreinte de %s impossible (%s)", src, e)
            job.failed += 1
            return None if isinstance(e, OSError) and e.errno else ""
        with self.store.tx() as c:
            c.execute("INSERT OR REPLACE INTO print VALUES (?, ?)", (sig, None if v is None else v.tobytes()))
        return sig

    def _entries(self) -> dict[str, PhotoEntry]:
        out: dict[str, PhotoEntry] = {}
        for lot in self.atelier.lots():
            try:
                out.update((e.key, e) for e in self.atelier.photos(lot))
            except (ValueError, FileNotFoundError):  # nom inutilisable, dossier disparu
                continue
        return out

    def _do_atelier(self, job: Job, vector) -> None:
        job.phase = "atelier"
        entries = {k: e for k, e in self._entries().items() if not e.is_video}
        with self.store.tx() as c:
            known = dict(c.execute("SELECT key, stamp FROM atelier"))
            c.executemany("DELETE FROM atelier WHERE key = ?", [(k,) for k in known if k not in entries])
        for key, e in entries.items():
            if self._stop.is_set():
                return
            if known.get(key) == (stamp := _stamp(e)):
                continue
            src = e.jpeg or e.source_file
            try:  # RAW seul : sa vignette suffit, le développer prend une à deux secondes
                seen = src if e.jpeg else self.previews.thumb(e.id, src)
            except Exception:  # noqa: BLE001 - illisible : `_print` le signalera
                seen = src
            if (sig := self._print(src, seen, vector, job)) is None:
                continue
            with self.store.tx() as c:
                c.execute("INSERT OR REPLACE INTO atelier VALUES (?, ?, ?)", (key, stamp, sig))

    def _do_library(self, job: Job, vector) -> None:
        with self.db.session() as s:
            rows = s.execute(select(Photo.id, Photo.rel_path, Photo.size, Photo.mtime_ns)).all()
        rows = [r for r in rows if not is_video(r.rel_path)]
        with self.store.tx() as c:
            known = {pid: (rel, stamp) for pid, rel, stamp in c.execute("SELECT pid, rel, stamp FROM library")}
            here = {r.id for r in rows}
            c.executemany("DELETE FROM library WHERE pid = ?", [(p,) for p in known if p not in here])
        self._changed = True
        now = {r.id: (r.rel_path, f"{r.size}:{r.mtime_ns}") for r in rows}
        todo = [(pid, *v) for pid, v in now.items() if known.get(pid) != v]
        job.phase, job.done, job.total = "library", len(rows) - len(todo), len(rows)
        for pid, rel, stamp in sorted(todo, key=lambda t: t[1]):
            if self._stop.is_set():
                return
            if self._want_atelier:  # des photos viennent d'arriver : elles passent devant
                self._want_atelier = False
                self._do_atelier(job, vector)
                job.phase = "library"
            old = known.get(pid)
            path = self.library / rel
            if old is not None and old[1] == stamp:  # seulement renommée ou déplacée
                with self.store.tx() as c:
                    c.execute("UPDATE library SET rel = ? WHERE pid = ?", (rel, pid))
            elif path.is_file():  # sinon déplacée depuis la lecture de l'index : au prochain passage
                if (sig := self._print(path, path, vector, job)) is None:
                    continue
                with self.store.tx() as c:
                    c.execute("INSERT OR REPLACE INTO library VALUES (?, ?, ?, ?)", (pid, rel, stamp, sig))
            self._changed = True
            job.done += 1
        with self.store.tx() as c:
            c.execute(
                "DELETE FROM print WHERE sig NOT IN (SELECT sig FROM library) AND sig NOT IN (SELECT sig FROM atelier)"
            )

    # --- lecture ---

    def status(self) -> dict:
        """`started` : un scan a déjà lancé le calcul ; sans lui, l'atelier ne peut prévenir de rien."""
        return {**asdict(self.job), "started": self.store.exists()}

    def _library(self) -> Known:
        with self._matrix_lock:
            fresh = self._matrix is not None and not self._changed
            if self._matrix is None or not fresh and self._due():
                self._changed = False
                with self.store.tx() as c:
                    rows = c.execute(
                        "SELECT l.pid, l.rel, l.stamp, l.sig, p.v FROM library l JOIN print p ON p.sig = l.sig"
                        " WHERE p.v IS NOT NULL ORDER BY l.pid"
                    ).fetchall()
                vectors = np.frombuffer(b"".join(r[4] for r in rows), np.float32).reshape(len(rows), -1 if rows else 0)
                self._matrix = [tuple(r[:4]) for r in rows], vectors
                self._matrix_at = time.monotonic()
            return self._matrix

    def _due(self) -> bool:
        return not self.job.running or time.monotonic() - self._matrix_at > STALE

    def matches(self) -> dict[str, list[dict]]:
        """Photos de l'atelier (identifiant) qui ressemblent à des photos de la bibliothèque, la plus ressemblante
        d'abord. Une photo mise de côté n'est pas signalée."""
        if not self.store.exists():
            return {}
        known, vectors = self._library()
        entries = {k: e for k, e in self._entries().items() if e.data.state != PhotoState.DISCARDED}
        if not known or not entries:
            return {}
        with self.store.tx() as c:
            rows = [
                (entries[key].id, v)
                for key, stamp, v in c.execute(
                    "SELECT a.key, a.stamp, p.v FROM atelier a JOIN print p ON p.sig = a.sig WHERE p.v IS NOT NULL"
                )
                if key in entries and _stamp(entries[key]) == stamp
            ]
        found: dict[str, list[tuple[float, int]]] = {}
        for i in range(0, len(rows), 256):
            part = rows[i : i + 256]
            sims = np.stack([np.frombuffer(v, np.float32) for _, v in part]) @ vectors.T
            for a, b in zip(*np.nonzero(sims >= THRESHOLD), strict=True):
                found.setdefault(part[a][0], []).append((float(sims[a, b]), int(b)))
        if not found:
            return {}
        photos = self._photos({known[b][0] for hits in found.values() for _, b in hits})
        out: dict[str, list[dict]] = {}
        for eid, hits in found.items():
            twins = []
            for score, b in sorted(hits, reverse=True):
                if (p := _current(photos, known[b])) is None:
                    continue
                twins.append({**{k: p[k] for k in ("uid", "rel", "folder_id")}, "score": round(min(score, 1.0), 3)})
                if len(twins) == SHOWN:
                    break
            if twins:
                out[eid] = twins
        return out

    def pairs(self, limit: int, min_score: float = THRESHOLD) -> dict:
        """Paires de photos de la bibliothèque qui se ressemblent, les plus ressemblantes d'abord, sans celles que
        l'utilisateur a refusées ni celles sous `min_score`. `total` : toutes ces paires ; `pairs` : les premières."""
        if not self.store.exists():
            return {"total": 0, "pairs": []}
        known, hits = self._found()
        hits = [h for h in hits if h[0] >= min_score]
        refused = self._refused()
        photos = self._photos({known[i][0] for _, a, b in hits for i in (a, b)})
        total, shown = 0, []
        for score, a, b in hits:
            pa, pb = _current(photos, known[a]), _current(photos, known[b])
            if pa is None or pb is None or _pair(known[a][3], known[b][3]) in refused:
                continue
            total += 1
            if len(shown) < limit:
                same = known[a][3] == known[b][3]
                shown.append({"score": round(min(score, 1.0), 3), "same": same, "photos": [pa["uid"], pb["uid"]]})
        details = self._details({u for p in shown for u in p["photos"]})
        for p in shown:
            p["photos"] = [details[u] for u in p["photos"] if u in details]
        return {"total": total, "pairs": [p for p in shown if len(p["photos"]) == 2]}

    def _found(self) -> tuple[list[tuple[int, str, str, str]], list[tuple[float, int, int]]]:
        """Toutes les paires au-dessus du seuil : quelques secondes pour 26 000 photos, donc gardées."""
        with self._pairs_lock:
            matrix = self._library()
            if self._pairs is None or self._pairs[0] is not matrix:
                self._pairs = matrix, _similar(matrix[1])
            return matrix[0], self._pairs[1]

    def _refused(self) -> set[tuple[str, str]]:
        if not self.refused.exists():
            return set()
        with self.refused.tx() as c:
            return set(c.execute("SELECT a, b FROM refused"))

    def refuse(self, uids: list[str], refused: bool) -> None:
        """« Pas un doublon », ou son annulation. `KeyError` : une photo n'a pas (ou plus) d'empreinte."""
        with self.db.session() as s:
            rels = {u: s.scalar(select(Photo.rel_path).where(Photo.uid == u)) for u in uids}
        with self.store.tx() as c:
            sigs = []
            for u in uids:
                row = c.execute("SELECT sig FROM library WHERE rel = ? AND sig != ''", (rels[u],)).fetchone()
                if row is None:
                    raise KeyError(u)
                sigs.append(row[0])
        with self.refused.tx() as c:
            if refused:
                c.execute("INSERT OR IGNORE INTO refused VALUES (?, ?)", _pair(*sigs))
            else:
                c.execute("DELETE FROM refused WHERE a = ? AND b = ?", _pair(*sigs))

    def _details(self, uids: set[str]) -> dict[str, dict]:
        """Ce qui aide à choisir laquelle garder."""
        tags = select(func.count()).where(PhotoTag.photo_id == Photo.id).correlate(Photo).scalar_subquery()
        out, todo = {}, sorted(uids)
        with self.db.session() as s:
            for i in range(0, len(todo), 500):
                q = select(Photo, tags, Favorite.photo_id).outerjoin(Favorite, Favorite.photo_id == Photo.id)
                for p, n, fav in s.execute(q.where(Photo.uid.in_(todo[i : i + 500]))):
                    out[p.uid] = {
                        "uid": p.uid,
                        "rel": p.rel_path,
                        "folder_id": p.folder_id,
                        "size": p.size,
                        "width": p.width,
                        "height": p.height,
                        "taken_at": p.taken_at.isoformat() if p.taken_at else None,
                        "precision": p.date_precision.value if p.date_precision else None,
                        "place": p.place,
                        "tags": n,
                        "favorite": fav is not None,
                    }
        return out

    def _photos(self, pids: set[int]) -> dict[int, dict]:
        ids, out = sorted(pids), {}
        with self.db.session() as s:
            for i in range(0, len(ids), 500):
                q = select(Photo.id, Photo.uid, Photo.rel_path, Photo.folder_id, Photo.size, Photo.mtime_ns)
                for r in s.execute(q.where(Photo.id.in_(ids[i : i + 500]))):
                    out[r.id] = {
                        "uid": r.uid,
                        "rel": r.rel_path,
                        "folder_id": r.folder_id,
                        "stamp": f"{r.size}:{r.mtime_ns}",
                    }
        return out


def _pair(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a <= b else (b, a)


def _current(photos: dict[int, dict], known: tuple[int, str, str, str]) -> dict | None:
    """La photo de l'index dont c'est l'empreinte. L'index a pu être reconstruit, ou un numéro resservir :
    il désignerait alors une autre photo."""
    pid, rel, stamp, _ = known
    p = photos.get(pid)
    return p if p is not None and (p["rel"] == rel or p["stamp"] == stamp) else None


def _similar(vectors: np.ndarray) -> list[tuple[float, int, int]]:
    """Paires (a < b) au-dessus du seuil, la plus ressemblante d'abord. Par blocs : la comparaison entière demanderait
    près de 3 Go pour 26 000 photos."""
    parts: list[np.ndarray] = []
    for i in range(0, len(vectors), 1024):
        sims = vectors[i : i + 1024] @ vectors[i:].T
        a, b = np.nonzero(sims >= THRESHOLD)
        up = b > a
        a, b = a[up], b[up]
        parts.append(np.stack([sims[a, b].astype(np.float64), a + i, b + i]))
        if sum(p.shape[1] for p in parts) > 2 * MAX_PAIRS:
            parts = [_best(parts)]
    if not parts:
        return []
    return [(float(s), int(a), int(b)) for s, a, b in _best(parts).T]


def _best(parts: list[np.ndarray]) -> np.ndarray:
    found = np.concatenate(parts, axis=1)
    return found[:, np.lexsort((found[2], found[1], -found[0]))[:MAX_PAIRS]]


def _stamp(e: PhotoEntry) -> str:
    src = e.jpeg or e.source_file
    size, mtime = e.stamps.get(src.name, (0, 0))
    return f"{size}:{mtime}"
