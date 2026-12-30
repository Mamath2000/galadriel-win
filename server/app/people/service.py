"""Visages, groupes et personnes d'une instance : analyse à la demande, rattachements, noms écrits dans les photos.

L'état voulu est dans la base des visages ; les tags des photos en découlent (`_write_names`). Une action ne fait que
changer l'état : l'écriture des fichiers suit en tâche de fond, reprend après un arrêt, et une annulation n'est qu'un
autre état à écrire.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from sqlalchemy import select

from .. import fsutil
from ..atelier.files import Atelier, photo_id
from ..atelier.previews import Previews
from ..db import Database
from ..db.models import Photo, PhotoTag, Tag, TagCategory
from ..library import writer
from ..video import is_video
from . import cluster, engine
from .atelier import AtelierPeople
from .detection import Detection
from .store import Backup, Store

log = logging.getLogger("galadriel.people")

BATCH = 300  # photos entre deux regroupements : ce qui est fait reste acquis si l'analyse est arrêtée
SAME_FACE = 0.6  # après une nouvelle détection : ressemblance qui fait reconnaître le même visage de la même photo
GUESS = 0.28  # au-dessous de THRESHOLD : un nom est proposé, pas rattaché
AMONG = 0.2  # au-dessous de GUESS : proposé quand on ne cherche que parmi les personnes d'un dossier
MARGIN = 0.04  # avance exigée sur la deuxième personne la plus ressemblante
OVERLAP = 0.1  # part tolérée de photos où la personne est déjà confirmée sur un autre visage
CHUNK = 500


class PeopleError(ValueError):
    """Demande impossible (message pour l'utilisateur)."""


class PeopleBusy(RuntimeError):
    """Une analyse est déjà en cours."""


RECENT = 12  # visages de la bande qui défile pendant l'analyse


@dataclass
class Job:
    label: str = ""
    running: bool = False
    phase: str = "models"  # models, analyze, group, done, error
    done: int = 0
    total: int = 0
    faces: int = 0  # visages trouvés dans les photos nouvelles
    skipped: int = 0  # photos déjà analysées
    off: int = 0  # photos laissées de côté : détection coupée
    failed: list[str] = field(default_factory=list)
    stopped: bool = False
    error: str | None = None
    atelier: bool = False  # photos de l'atelier, lancée toute seule
    recent: list[int] = field(default_factory=list)  # derniers visages trouvés, pour la bande à l'écran
    photos: frozenset[int] = frozenset()  # photos de l'index demandées

    def as_dict(self) -> dict:
        out = {k: v for k, v in self.__dict__.items() if k != "photos"}
        return {**out, "failed": len(self.failed), "failed_examples": self.failed[:5]}


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n > 1 else ''}"


def _chunks(ids: Iterable, size: int = CHUNK):
    ids = list(ids)
    for i in range(0, len(ids), size):
        yield ids[i : i + size]


def _marks(ids: list) -> str:
    return ",".join("?" * len(ids))


class People:
    def __init__(
        self,
        db: Database,
        library: Path,
        folder: Path,
        backup: Path,
        models: Path,
        journal: Callable[[str | None, str], writer.Journal],
        atelier: Atelier,
        previews: Previews,
    ):
        self.db, self.library = db, library
        self.store = Store(folder / "people.db")
        self.crops = folder / "faces"
        self.backup = Backup(self.store, backup)
        self.models = models
        self._journal = journal
        self.job = Job()
        self._job_lock = threading.Lock()
        self._job_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._closing = threading.Event()
        # écriture des noms
        self._write_lock = threading.Lock()
        self._write_thread: threading.Thread | None = None
        self._write_again = False
        self._write_error: str | None = None
        self._write_failed: dict[tuple[int, str], str] = {}
        self._username: str | None = None
        self.atelier = AtelierPeople(self, atelier, previews)
        self.detection = Detection(self)

    # --- cycle de vie ---

    def resume(self) -> None:
        """À l'ouverture du moteur local : termine les écritures interrompues par un arrêt."""
        if not self.store.empty():
            if self.backup.stale():
                self.backup.soon()
            self._kick(self._username)

    def close(self) -> None:
        self._closing.set()
        self._stop.set()
        for t in (self._job(), self._writer()):
            if t is not None:
                t.join(30)
        self.backup.flush()

    # Lus sous le verrou qui les crée et les démarre : un fil pas encore démarré ne peut pas être attendu.
    def _job(self) -> threading.Thread | None:
        with self._job_lock:
            return self._job_thread

    def _writer(self) -> threading.Thread | None:
        with self._write_lock:
            return self._write_thread

    def wait(self, timeout: float = 60) -> None:
        """Attend la fin des analyses et de l'écriture des noms (tests)."""
        while (t := self._job()) is not None:
            t.join(timeout)
            if t is self._job():
                break
        if (t := self._writer()) is not None:
            t.join(timeout)

    def flush_names(self, timeout: float) -> None:
        """Attend que les noms soient écrits dans les photos, ou retirés (avant de déplacer des fichiers)."""
        if (t := self._writer()) is not None:
            t.join(timeout)
            if t.is_alive():
                raise PeopleBusy("l'écriture des noms n'est pas terminée")

    # --- analyse ---

    def analyze(self, photo_ids: list[int], label: str) -> None:
        """Lance l'analyse de ces photos (identifiants de l'index) en tâche de fond."""
        if self.job.running and self.job.atelier:  # lancée toute seule : elle laisse la place, et reprendra ensuite
            self.atelier.yield_to()
            self._stop.set()
            if (t := self._job()) is not None:
                t.join(30)
            self.atelier.resume_after()
        self._start(
            Job(label=label, total=len(photo_ids), photos=frozenset(photo_ids)), lambda job: self._run(job, photo_ids)
        )

    def start_atelier(self) -> bool:
        """Lance l'analyse des photos de l'atelier ; faux si une autre est en cours."""
        try:
            self._start(Job(label="Atelier", atelier=True), lambda job: self.atelier.run(job, self._stop))
        except PeopleBusy:
            return False
        return True

    def _start(self, job: Job, work: Callable[[Job], None]) -> None:
        with self._job_lock:
            if self.job.running or self._closing.is_set():
                raise PeopleBusy("une identification est déjà en cours")
            self.backup.restore()
            self._stop.clear()
            job.running = True
            self.job = job
            self._job_thread = threading.Thread(
                target=self._work, args=(job, work), name="galadriel-people", daemon=True
            )
            self._job_thread.start()

    def stop(self) -> None:
        """Arrête l'analyse après la photo en cours ; ce qui est déjà analysé est gardé et regroupé."""
        if self.job.atelier:
            self.atelier.pause()
        self._stop.set()

    def _work(self, job: Job, work: Callable[[Job], None]) -> None:
        try:
            work(job)
            job.stopped = self._stop.is_set()
            job.phase = "done"
        except Exception as e:  # noqa: BLE001 - rapporté à l'écran
            log.exception("identification des personnes en échec")
            job.phase, job.error = "error", str(e)
        finally:
            job.running = False
            self.backup.soon()
        if not self._closing.is_set():
            self.atelier.after_job()

    def _run(self, job: Job, ids: list[int]) -> None:
        with self.store.tx() as c:
            self._reconcile(c)
        net = None
        job.phase = "analyze"
        for batch in _chunks(ids, BATCH):
            with self.db.session() as s:
                rows = s.execute(
                    select(Photo.id, Photo.rel_path, Photo.size, Photo.mtime_ns).where(Photo.id.in_(batch))
                ).all()
            with self.store.tx() as c:
                off = self.detection.off(c, rows)
            for row in sorted(rows, key=lambda r: r.rel_path):
                if self._stop.is_set():
                    break
                if row.id in off:
                    job.off += 1
                    job.done += 1
                    continue
                if is_video(row.rel_path):
                    job.skipped += 1
                    job.done += 1
                    continue
                if not self._known(row):
                    if net is None:
                        job.phase = "models"
                        net = engine.load(self.models)
                        job.phase = "analyze"
                    try:
                        job.faces += self._analyze(net, row)
                    except Exception as e:  # noqa: BLE001 - photo illisible : signalée, l'analyse continue
                        log.warning("visages : %s non analysée (%s)", row.rel_path, e)
                        job.failed.append(f"{row.rel_path} : {e}")
                else:
                    job.skipped += 1
                job.done += 1
            job.phase = "group"
            with self.store.tx() as c:
                self.detection.refresh(c)  # réglage changé pendant l'analyse
                self.group(c)
            job.phase = "analyze"
            if self._stop.is_set():
                break

    def _known(self, row) -> bool:
        """La photo est-elle déjà analysée ? Un fichier modifié dont l'image n'a pas changé (tag, date) l'est toujours ;
        une photo déplacée hors de Galadriel est reconnue à son image."""
        checked = f"{row.size}:{row.mtime_ns}"
        with self.store.tx() as c:
            mine = c.execute("SELECT * FROM photo WHERE pid = ? AND missing = 0", (row.id,)).fetchone()
            if mine is not None and mine["checked"] == checked:
                return True
            if mine is not None and not mine["checked"]:
                return False  # jamais analysée : seulement un réglage de détection
        path = self.library / row.rel_path
        try:
            sig, orientation = engine.fingerprint(path)
        except Exception:  # noqa: BLE001 - l'analyse dira pourquoi
            return False
        with self.store.tx() as c:
            if mine is None:
                mine = c.execute("SELECT * FROM photo WHERE sig = ? AND missing = 1 LIMIT 1", (sig,)).fetchone()
            if mine is None or not mine["checked"] or mine["sig"] != sig or mine["orientation"] != orientation:
                return False
            c.execute(
                "UPDATE photo SET pid = ?, rel = ?, size = ?, mtime_ns = ?, checked = ?, missing = 0, refused = NULL"
                " WHERE id = ?",
                (row.id, row.rel_path, row.size, row.mtime_ns, checked, mine["id"]),
            )
        return True

    def _analyze(self, net: engine.Engine, row) -> int:
        path = self.library / row.rel_path
        sig, orientation = engine.fingerprint(path)
        found = net.faces(path)
        with self.store.tx() as c:
            mine = c.execute("SELECT id FROM photo WHERE pid = ? AND missing = 0", (row.id,)).fetchone()
            if mine is None:
                mine = c.execute("SELECT id FROM photo WHERE sig = ? AND missing = 1 LIMIT 1", (sig,)).fetchone()
            values = (row.id, row.rel_path, row.size, row.mtime_ns, sig, orientation, f"{row.size}:{row.mtime_ns}")
            if mine is None:
                photo = c.execute(
                    "INSERT INTO photo (pid, rel, size, mtime_ns, sig, orientation, checked) VALUES (?,?,?,?,?,?,?)",
                    values,
                ).lastrowid
            else:
                photo = mine["id"]
                c.execute(
                    "UPDATE photo SET pid = ?, rel = ?, size = ?, mtime_ns = ?, sig = ?, orientation = ?, checked = ?,"
                    " missing = 0, refused = NULL WHERE id = ?",
                    (*values, photo),
                )
            crops = self.keep_faces(c, photo, found)
        self.save_crops(crops)
        return len(found)

    def keep_faces(self, c: sqlite3.Connection, photo: int, found: list[engine.Found]) -> list[tuple[int, bytes]]:
        """Visages trouvés sur une photo. Un visage déjà connu garde son groupe. Rend les vignettes à enregistrer."""
        old = c.execute("SELECT id, vector FROM face WHERE photo = ?", (photo,)).fetchall()
        same = _match([np.frombuffer(o["vector"], np.float32) for o in old], [f.vector for f in found])
        crops = []
        for i, f in enumerate(found):
            data = (*f.box, f.score, f.vector.tobytes())
            if i in same:
                fid = old[same[i]]["id"]
                c.execute("UPDATE face SET x=?, y=?, w=?, h=?, score=?, vector=? WHERE id = ?", (*data, fid))
            else:
                fid = c.execute(
                    "INSERT INTO face (photo, x, y, w, h, score, vector) VALUES (?,?,?,?,?,?,?)", (photo, *data)
                ).lastrowid
            crops.append((fid, f.crop))
        self.drop_faces(c, [o["id"] for j, o in enumerate(old) if j not in same.values()])
        return crops

    def drop_faces(self, c: sqlite3.Connection, faces: list[int]) -> None:
        for f in faces:
            for table in ("refusal", "apart"):
                c.execute(f"DELETE FROM {table} WHERE face = ?", (f,))
            c.execute("DELETE FROM face WHERE id = ?", (f,))
            fsutil.unlink(self._crop(f), missing_ok=True)

    def save_crops(self, crops: list[tuple[int, bytes]]) -> None:
        for fid, data in crops:
            self._save_crop(fid, data)
        self.job.recent = [*self.job.recent, *(fid for fid, _ in crops)][-RECENT:]

    def group(self, c: sqlite3.Connection) -> None:
        """Range les visages nouveaux : réunis entre eux et avec les groupes que l'utilisateur n'a pas confirmés. Un
        groupe confirmé n'est jamais modifié ici : ce qui lui ressemble forme un groupe rattaché, à confirmer."""
        rows = c.execute(
            "SELECT f.id, f.photo, f.vector, f.grp FROM face f LEFT JOIN grp g ON g.id = f.grp"
            " WHERE f.excluded = 0 AND (f.grp IS NULL OR g.state IS NOT 'confirmed')"
            " ORDER BY f.grp IS NULL, f.grp, f.id"
        ).fetchall()
        if any(r["grp"] is None for r in rows):
            nodes: dict[object, list[sqlite3.Row]] = {}
            for r in rows:
                nodes.setdefault(("g", r["grp"]) if r["grp"] else ("f", r["id"]), []).append(r)
            members = list(nodes.values())
            sums = np.array([np.sum([np.frombuffer(r["vector"], np.float32) for r in m], axis=0) for m in members])
            label = cluster.merge(
                sums, np.array([len(m) for m in members]), [[r["photo"] for r in m] for m in members],
                self._apart_pairs(c, {r["id"]: i for i, m in enumerate(members) for r in m}),
            )  # fmt: skip
            target: dict[int, int] = {}
            for i, m in enumerate(members):  # les groupes existants d'abord : le plus ancien numéro est gardé
                root = label[i]
                if root not in target:
                    target[root] = m[0]["grp"] or c.execute("INSERT INTO grp DEFAULT VALUES").lastrowid
                if m[0]["grp"] != target[root]:
                    c.executemany("UPDATE face SET grp = ? WHERE id = ?", [(target[root], r["id"]) for r in m])
            self.store.forget_actions(c)
        self.settle(c)

    @staticmethod
    def _apart_pairs(c: sqlite3.Connection, node: dict[int, int]) -> set[tuple[int, int]]:
        """Paires de nœuds séparées par l'utilisateur. `node` : le nœud de chaque visage considéré."""
        cuts: dict[int, tuple[set[int], set[int]]] = defaultdict(lambda: (set(), set()))
        for r in c.execute("SELECT cut, face, side FROM apart"):
            if r["face"] in node:
                cuts[r["cut"]][r["side"]].add(node[r["face"]])
        return {(a, b) for one, two in cuts.values() for a in one for b in two if a != b}

    # --- cohérence avec l'index ---

    def _reconcile(self, c: sqlite3.Connection) -> None:
        """Retrouve dans l'index les photos analysées : renommées ou déplacées par Galadriel (même identifiant), index
        reconstruit (même chemin, même fichier), ou absentes (leurs visages sont gardés, mais plus montrés)."""
        mine = c.execute("SELECT * FROM photo WHERE atelier IS NULL").fetchall()
        if not mine:
            return
        by_pid, by_rel = {}, {}
        cols = (Photo.id, Photo.rel_path, Photo.size, Photo.mtime_ns)
        with self.db.session() as s:
            for ids in _chunks(m["pid"] for m in mine):
                by_pid.update({r.id: r for r in s.execute(select(*cols).where(Photo.id.in_(ids)))})
            lost = [m["rel"] for m in mine if m["pid"] not in by_pid or by_pid[m["pid"]].rel_path != m["rel"]]
            for rels in _chunks(lost):
                by_rel.update({r.rel_path: r for r in s.execute(select(*cols).where(Photo.rel_path.in_(rels)))})
        for m in mine:
            a, b = by_pid.get(m["pid"]), by_rel.get(m["rel"])
            if a is not None and a.rel_path == m["rel"]:
                hit = a
            else:
                near = [r for r in (a, b) if r is not None]
                hit = next((r for r in near if (r.size, r.mtime_ns) == (m["size"], m["mtime_ns"])), None)
                tried = ",".join(f"{r.id}:{r.size}:{r.mtime_ns}" for r in near)
                if hit is None and near and m["refused"] != tried:  # autre date : seule l'image fait foi
                    hit = next((r for r in near if self._same_image(r.rel_path, m["sig"])), None)
                    if hit is None:
                        c.execute("UPDATE photo SET refused = ? WHERE id = ?", (tried, m["id"]))
            if hit is None:
                if not m["missing"]:
                    c.execute("UPDATE photo SET missing = 1 WHERE id = ?", (m["id"],))
            elif (hit.id, hit.rel_path, hit.size, hit.mtime_ns, 0) != tuple(
                m[k] for k in ("pid", "rel", "size", "mtime_ns", "missing")
            ):
                c.execute(
                    "UPDATE photo SET pid = ?, rel = ?, size = ?, mtime_ns = ?, missing = 0, refused = NULL"
                    " WHERE id = ?",
                    (hit.id, hit.rel_path, hit.size, hit.mtime_ns, m["id"]),
                )
        if self.detection.refresh(c):  # photo passée dans un dossier réglé autrement
            self.settle(c)

    def _same_image(self, rel: str, sig: str) -> bool:
        try:
            return engine.fingerprint(self.library / rel)[0] == sig
        except Exception:  # noqa: BLE001 - fichier absent ou illisible
            return False

    # --- propositions ---

    def settle(self, c: sqlite3.Connection) -> None:
        """Après tout changement : groupes vides et personnes sans groupe retirés, puis personne proposée à chaque
        groupe non confirmé. Sur une photo coupée, il ne reste que les visages identifiés."""
        self.detection.hide(c)
        c.execute("DELETE FROM grp WHERE NOT EXISTS (SELECT 1 FROM face WHERE face.grp = grp.id)")
        self._suggest(c)
        gone = [
            r["id"]
            for r in c.execute(
                "SELECT id FROM person p WHERE NOT EXISTS (SELECT 1 FROM grp WHERE person = p.id)"
                " AND NOT EXISTS (SELECT 1 FROM refusal WHERE person = p.id)"  # sinon le refus serait oublié
            )
        ]
        for pid in gone:
            c.execute("UPDATE grp SET guess = NULL WHERE guess = ?", (pid,))
            c.execute("DELETE FROM person WHERE id = ?", (pid,))

    def _suggest(self, c: sqlite3.Connection) -> None:
        rows = c.execute(
            "SELECT f.id, f.photo, f.vector, f.grp, g.person, g.state FROM face f JOIN grp g ON g.id = f.grp"
        ).fetchall()
        groups: dict[int, list[sqlite3.Row]] = defaultdict(list)
        for r in rows:
            groups[r["grp"]].append(r)
        todo = [g for g, m in groups.items() if m[0]["state"] != "confirmed"]
        known = [g for g, m in groups.items() if m[0]["state"] == "confirmed"]
        if not todo:
            return
        refused: dict[int, set[int]] = defaultdict(set)
        for r in c.execute("SELECT face, person FROM refusal"):
            refused[r["face"]].add(r["person"])
        present: dict[int, set[int]] = defaultdict(set)  # personne -> photos où elle est confirmée
        for g in known:
            present[groups[g][0]["person"]].update(r["photo"] for r in groups[g])

        def stack(ids: list[int]) -> tuple[np.ndarray, np.ndarray]:
            sums = [np.sum([np.frombuffer(r["vector"], np.float32) for r in groups[g]], axis=0) for g in ids]
            return np.array(sums), np.array([len(groups[g]) for g in ids], np.float32)

        sim = cluster.similarity(*stack(todo), *stack(known)) if known else np.zeros((len(todo), 0))
        # Séparé par l'utilisateur d'un groupe de cette personne : ce n'est pas elle.
        separated: dict[int, set[int]] = defaultdict(set)
        for pair in self._apart_pairs(c, {r["id"]: r["grp"] for r in rows}):
            for g, other in (pair, pair[::-1]):
                if groups[other][0]["state"] == "confirmed":
                    separated[g].add(groups[other][0]["person"])
        votes = self._tag_votes(c, [r for g in todo for r in groups[g]])
        ranked: dict[int, list[tuple[float, int]]] = {}  # groupe -> (ressemblance, personne), la meilleure d'abord
        for i, g in enumerate(todo):
            no = separated[g].union(*(refused[r["id"]] for r in groups[g]))
            scores: dict[int, float] = {}
            for j, k in enumerate(known):
                who = groups[k][0]["person"]
                if who not in no:
                    scores[who] = max(scores.get(who, -1.0), float(sim[i, j]))
            ranked[g] = sorted(((v, who) for who, v in scores.items()), reverse=True)
        chosen = self._share_out(ranked, {g: {r["photo"] for r in groups[g]} for g in todo}, present)
        for g in todo:
            faces = groups[g]
            no = separated[g].union(*(refused[r["id"]] for r in faces))
            person, guess = chosen.get(g, (None, None))
            # Déjà taguée à la main : une photo à un seul visage et une seule personne dit qui c'est.
            names = {votes[r["id"]] for r in faces if r["id"] in votes}
            if len({_key(n) for n in names}) == 1:
                told = self._person(c, names.pop())
                if told not in no:
                    if person in (None, told):
                        person, guess = told, None
                    else:  # les deux se contredisent : à l'utilisateur de dire
                        person, guess = None, told
            c.execute(
                "UPDATE grp SET person = ?, state = ?, guess = ? WHERE id = ? AND (person IS NOT ? OR guess IS NOT ?)",
                (person, "auto" if person else None, guess, g, person, guess),
            )

    @staticmethod
    def _share_out(
        ranked: dict[int, list[tuple[float, int]]], photos: dict[int, set[int]], present: dict[int, set[int]]
    ) -> dict[int, tuple[int | None, int | None]]:
        """Groupe -> (personne sûre, personne douteuse). Une personne n'est qu'une fois sur une photo : là où deux
        visages lui ressemblent, le plus ressemblant la prend. L'autre reçoit la suivante, jamais comme sûre."""
        taken: dict[int, set[int]] = defaultdict(set, {who: set(p) for who, p in present.items()})

        def free(g: int, who: int) -> bool:
            return len(photos[g] & taken[who]) <= OVERLAP * len(photos[g])

        out: dict[int, tuple[int | None, int | None]] = {}
        sure = []
        for g, best in ranked.items():
            lead = best[0][0] - (best[1][0] if len(best) > 1 else -1.0) if best else 0.0
            if best and best[0][0] >= cluster.THRESHOLD and lead >= MARGIN:
                sure.append((*best[0], g))
        for _, who, g in sorted(sure, key=lambda t: (-t[0], t[2])):
            if free(g, who):
                out[g] = (who, None)
                taken[who] |= photos[g]
        doubts = [(v, who, g) for g, best in ranked.items() if g not in out for v, who in best if v >= GUESS]
        for _, who, g in sorted(doubts, key=lambda t: (-t[0], t[2])):
            if g not in out and free(g, who):
                out[g] = (None, who)
                taken[who] |= photos[g]
        return out

    def _tag_votes(self, c: sqlite3.Connection, faces: list[sqlite3.Row]) -> dict[int, str]:
        """Visage -> nom, pour les photos à un seul visage qui portent un seul tag de personne, posé à la main."""
        photos = {r["photo"]: r["id"] for r in faces}
        alone: dict[int, int] = {}  # photo de l'index -> visage
        for ids in _chunks(photos):
            for r in c.execute(
                "SELECT p.id, p.pid FROM photo p JOIN face f ON f.photo = p.id"
                f" WHERE p.missing = 0 AND p.atelier IS NULL AND p.id IN ({_marks(ids)})"
                " AND NOT EXISTS (SELECT 1 FROM written w WHERE w.photo = p.id) GROUP BY p.id HAVING count(*) = 1",
                ids,
            ):
                alone[r["pid"]] = photos[r["id"]]
        return {alone[pid]: next(iter(names)) for pid, names in self._tags(alone).items() if len(names) == 1}

    def _tags(self, pids: Iterable[int]) -> dict[int, set[str]]:
        """Tags de personne des photos de l'index."""
        out: dict[int, set[str]] = defaultdict(set)
        with self.db.session() as s:
            for ids in _chunks(pids):
                for pid, name in s.execute(
                    select(PhotoTag.photo_id, Tag.name)
                    .join(Tag, Tag.id == PhotoTag.tag_id)
                    .where(Tag.category == TagCategory.PERSON, PhotoTag.photo_id.in_(ids))
                ):
                    out[pid].add(name)
        return out

    def _person(self, c: sqlite3.Connection, name: str) -> int:
        """La personne de ce nom, créée au besoin. L'orthographe d'un tag déjà utilisé est reprise."""
        name = " ".join(name.split())
        try:
            writer.check_name(name)
        except writer.WriteError as e:
            raise PeopleError(str(e)) from None
        row = c.execute("SELECT id FROM person WHERE key = ?", (_key(name),)).fetchone()
        if row is not None:
            return row["id"]
        with self.db.session() as s:
            for used in s.scalars(select(Tag.name).where(Tag.category == TagCategory.PERSON)):
                if _key(used) == _key(name):
                    name = used
        return c.execute("INSERT INTO person (name, key) VALUES (?, ?)", (name, _key(name))).lastrowid

    # --- actions ---

    def attach(
        self,
        groups: list[int],
        faces: list[int],
        person: int | None,
        name: str | None,
        user: str | None,
        *,
        lone: bool = False,
    ):
        """« C'est Paul » : des groupes entiers, ou des visages choisis, sont confirmés pour cette personne. `lone` :
        nommé sur sa photo, sans voir le reste de son groupe, dont on ne conclut donc rien : il pourra être proposé."""
        with self.store.action("") as (c, text):
            pid = self._existing_person(c, person) if person is not None else self._person(c, name or "")
            who = c.execute("SELECT name FROM person WHERE id = ?", (pid,)).fetchone()["name"]
            whole, picked = self._selection(c, groups, faces)
            moved = [r["id"] for r in picked] + [r["id"] for g in whole for r in self._faces(c, g)]
            c.executemany("DELETE FROM refusal WHERE face = ? AND person = ?", [(f, pid) for f in moved])
            fresh = self._take_out(c, picked, keep=pid, cut=not lone)
            for g in [*whole, *fresh]:
                self._leave(c, g, unless=pid)
                c.execute("UPDATE grp SET person = ?, state = 'confirmed', guess = NULL WHERE id = ?", (pid, g))
            joined = self._join_alike(c, pid, {*whole, *fresh})
            self.settle(c)
            if len(whole) == 1 and not fresh:
                text[0] = f"Groupe {whole[0]} confirmé pour {who}"
            elif whole and not fresh:
                text[0] = f"{len(whole)} groupes confirmés pour {who}"
            else:
                text[0] = f"{_plural(len(moved), 'visage')} rattaché{'s' if len(moved) > 1 else ''} à {who}"
            if len(joined) == 1:  # le numéro qui change : dit, pour que le groupe ne semble pas avoir disparu
                ((old, new),) = joined.items()
                text[0] += f" ; le groupe {old} est réuni au groupe {new}, qui lui ressemble"
        return self._changed(text[0], user)

    def detach(self, groups: list[int], user: str | None):
        """« Ce n'est pas Paul » : les groupes attendent un autre nom, et ne lui sont plus proposés."""
        with self.store.action("") as (c, text):
            whole, _ = self._selection(c, groups, [])
            for g in whole:
                self._leave(c, g)
                c.execute("UPDATE grp SET person = NULL, state = NULL, guess = NULL WHERE id = ?", (g,))
            self.settle(c)
            text[0] = (
                f"Groupe {whole[0]} retiré, il attend un autre nom"
                if len(whole) == 1
                else f"{len(whole)} groupes retirés, ils attendent un autre nom"
            )
        return self._changed(text[0], user)

    def split(self, faces: list[int], user: str | None):
        """Sort des visages de leur groupe : ils en forment un nouveau, jamais réuni au premier."""
        with self.store.action("") as (c, text):
            whole, picked = self._selection(c, [], faces)
            if whole or not picked:
                raise PeopleError("laisser au moins un visage dans le groupe")
            fresh = self._take_out(c, picked)
            self.settle(c)
            where = f"le groupe {fresh[0]}" if len(fresh) == 1 else "de nouveaux groupes"
            text[0] = f"{_plural(len(picked), 'visage')} mis à part dans {where}"
        return self._changed(text[0], user)

    def exclude(self, groups: list[int], faces: list[int], user: str | None):
        """Visages à ne plus jamais proposer (passants, reflets…) ; récupérables."""
        with self.store.action("") as (c, text):
            whole, picked = self._selection(c, groups, faces)
            ids = [r["id"] for r in picked] + [r["id"] for g in whole for r in self._faces(c, g)]
            c.executemany("UPDATE face SET grp = NULL, excluded = 1 WHERE id = ?", [(f,) for f in ids])
            self.settle(c)
            text[0] = f"{_plural(len(ids), 'visage')} exclu{'s' if len(ids) > 1 else ''}"
        return self._changed(text[0], user)

    def restore(self, faces: list[int], user: str | None):
        """Reprend des visages exclus : chacun revient seul, sans nom."""
        with self.store.action("") as (c, text):
            for f in faces:
                if c.execute("SELECT 1 FROM face WHERE id = ? AND excluded = 1", (f,)).fetchone() is None:
                    raise PeopleError("visage introuvable parmi les exclus")
                g = c.execute("INSERT INTO grp DEFAULT VALUES").lastrowid
                c.execute("UPDATE face SET grp = ?, excluded = 0 WHERE id = ?", (g, f))
            self.settle(c)
            text[0] = f"{_plural(len(faces), 'visage')} repris"
        return self._changed(text[0], user)

    def confirm(self, pairs: list[tuple[int, int]], user: str | None):
        """Noms proposés acceptés en validant une photo : (visage, personne) tels qu'affichés. Un visage qui a changé
        entre-temps est laissé à confirmer."""
        try:
            return self._changed(self._confirm(pairs), user)
        except PeopleError as e:
            return {"summary": str(e)}

    def _confirm(self, pairs: list[tuple[int, int]]) -> str:
        done = []
        with self.store.action("") as (c, text):
            for face, person in pairs:
                row = c.execute(
                    "SELECT f.id, f.photo, f.grp, f.vector FROM face f JOIN grp g ON g.id = f.grp"
                    " WHERE f.id = ? AND g.person = ? AND g.state = 'auto'",
                    (face, person),
                ).fetchone()
                if row is None:
                    continue
                whole, picked = self._selection(c, [], [face])
                fresh = [*whole, *self._take_out(c, picked, keep=person, cut=False)]
                for g in fresh:
                    c.execute("UPDATE grp SET person = ?, state = 'confirmed', guess = NULL WHERE id = ?", (person, g))
                self._join_alike(c, person, set(fresh))
                done.append(c.execute("SELECT name FROM person WHERE id = ?", (person,)).fetchone()["name"])
            if not done:
                raise PeopleError("rien à confirmer")
            self.settle(c)
            text[0] = f"{', '.join(done)} : confirmé sur une photo"
        return text[0]

    def rename(self, person: int, name: str, user: str | None):
        """Corrige le nom d'une personne ; si ce nom est déjà celui d'une autre, les deux n'en font plus qu'une."""
        with self.store.action("") as (c, text):
            pid = self._existing_person(c, person)
            old = c.execute("SELECT name FROM person WHERE id = ?", (pid,)).fetchone()["name"]
            clean = " ".join(name.split())
            same = c.execute("SELECT id FROM person WHERE key = ?", (_key(clean),)).fetchone()
            if same is not None and same["id"] == pid:
                c.execute("UPDATE person SET name = ? WHERE id = ?", (clean, pid))
            else:
                into = self._person(c, clean)
                c.execute("INSERT OR IGNORE INTO refusal SELECT face, ? FROM refusal WHERE person = ?", (into, pid))
                c.execute("UPDATE grp SET person = ? WHERE person = ?", (into, pid))
                pid = into
            self.settle(c)
            text[0] = f"{old} renommé en {clean}"
        return {**self._changed(text[0], user), "person": pid}

    def undo(self, user: str | None, action: int | None = None):
        """Défait la dernière action (`action` : si c'est bien elle) ; les noms écrits dans les photos suivent."""
        summary = self.store.undo(action)
        if summary is None:
            raise PeopleError("rien à annuler")
        return self._changed(f"Annulé : {summary}", user)

    def _changed(self, summary: str, user: str | None) -> dict:
        self.backup.soon()
        self._kick(user)
        return {"summary": summary}

    @staticmethod
    def _existing_person(c: sqlite3.Connection, person: int) -> int:
        if c.execute("SELECT 1 FROM person WHERE id = ?", (person,)).fetchone() is None:
            raise PeopleError("personne introuvable")
        return person

    @staticmethod
    def _faces(c: sqlite3.Connection, group: int) -> list[sqlite3.Row]:
        return c.execute("SELECT id, photo, grp, vector FROM face WHERE grp = ? ORDER BY id", (group,)).fetchall()

    def _selection(self, c: sqlite3.Connection, groups: list[int], faces: list[int]):
        """Groupes entiers, et visages pris dans d'autres groupes. Un groupe dont tous les visages sont choisis compte
        comme entier, sauf un visage isolé : plusieurs isolés réunis sous un nom forment un seul groupe."""
        whole = list(dict.fromkeys(groups))
        for g in whole:
            if not self._faces(c, g):
                raise PeopleError("groupe introuvable : la page n'est plus à jour")
        chosen: dict[int, list[sqlite3.Row]] = defaultdict(list)
        for f in dict.fromkeys(faces):
            row = c.execute("SELECT id, photo, grp, vector FROM face WHERE id = ?", (f,)).fetchone()
            if row is None or row["grp"] is None:
                raise PeopleError("visage introuvable : la page n'est plus à jour")
            if row["grp"] not in whole:
                chosen[row["grp"]].append(row)
        picked = []
        for g, rows in chosen.items():
            size = len(self._faces(c, g))
            if len(rows) == size and (size > 1 or len(chosen) == 1):
                whole.append(g)
            else:
                picked += rows
        return whole, picked

    def _take_out(
        self, c: sqlite3.Connection, rows: list[sqlite3.Row], keep: int | None = None, cut: bool = True
    ) -> list[int]:
        """Sort des visages de leurs groupes. Chaque groupe d'origine en est séparé pour de bon (sans `cut` : seulement
        s'il est à quelqu'un d'autre), et sa personne (sauf `keep`) refusée à ces visages. Rend les nouveaux groupes :
        un seul, sauf visages d'une même photo ; sans personne donnée (`keep`), un par groupe d'origine."""
        sources: dict[int, list[sqlite3.Row]] = defaultdict(list)
        for r in rows:
            sources[r["grp"]].append(r)
        for g, out in sources.items():
            taken = {r["id"] for r in out}
            rest = [r for r in self._faces(c, g) if r["id"] not in taken]
            person = c.execute("SELECT person FROM grp WHERE id = ?", (g,)).fetchone()["person"]
            if person is not None and person != keep:
                c.executemany("INSERT OR IGNORE INTO refusal VALUES (?, ?)", [(f, person) for f in taken])
            if rest and (cut or person not in (None, keep)):
                number = c.execute("SELECT coalesce(max(cut), 0) + 1 FROM apart").fetchone()[0]
                c.executemany("INSERT INTO apart VALUES (?, ?, 0)", [(number, r["id"]) for r in rest])
                c.executemany("INSERT INTO apart VALUES (?, ?, 1)", [(number, f) for f in taken])
        fresh: list[int] = []
        for pool in [rows] if keep is not None else sources.values():
            made: list[tuple[int, set[int]]] = []
            for r in pool:
                spot = next((m for m in made if r["photo"] not in m[1]), None)
                if spot is None:
                    spot = (c.execute("INSERT INTO grp DEFAULT VALUES").lastrowid, set())
                    made.append(spot)
                spot[1].add(r["photo"])
                c.execute("UPDATE face SET grp = ? WHERE id = ?", (spot[0], r["id"]))
            fresh += [m[0] for m in made]
        return fresh

    def _leave(self, c: sqlite3.Connection, group: int, unless: int | None = None) -> None:
        """Le groupe quitte sa personne : elle ne lui sera plus proposée."""
        person = c.execute("SELECT coalesce(person, guess) p FROM grp WHERE id = ?", (group,)).fetchone()["p"]
        if person is not None and person != unless:
            c.execute("INSERT OR IGNORE INTO refusal SELECT id, ? FROM face WHERE grp = ?", (person, group))

    def _join_alike(self, c: sqlite3.Connection, person: int, fresh: set[int]) -> dict[int, int]:
        """Réunit les groupes qu'on vient de confirmer à ceux de la même personne qui leur ressemblent : sans cela, une
        personne gagnerait un groupe par dossier analysé. Rend {groupe disparu: groupe gardé}."""
        ids = [
            r["id"]
            for r in c.execute(
                "SELECT id FROM grp WHERE person = ? AND state = 'confirmed'"
                " AND EXISTS (SELECT 1 FROM face WHERE face.grp = grp.id) ORDER BY id",
                (person,),
            )
        ]
        members = [self._faces(c, g) for g in ids]
        node = {r["id"]: i for i, m in enumerate(members) for r in m}
        apart = self._apart_pairs(c, node)
        apart |= {(i, j) for i, a in enumerate(ids) for j, b in enumerate(ids) if i < j and not {a, b} & fresh}
        sums = np.array([np.sum([np.frombuffer(r["vector"], np.float32) for r in m], axis=0) for m in members])
        label = cluster.merge(
            sums, np.array([len(m) for m in members]), [[r["photo"] for r in m] for m in members], apart
        )
        gone = {ids[i]: ids[root] for i, root in enumerate(label) if i != root}
        for old, new in gone.items():
            c.execute("UPDATE face SET grp = ? WHERE grp = ?", (new, old))
        return gone

    # --- lectures ---

    def overview(self) -> dict:
        """Personnes, comptes de ce qui attend, analyse et écriture en cours."""
        if self.store.empty():
            self.backup.restore()
        out = {
            "job": self.job.as_dict(),
            "people": [],
            "loose": 0,
            "lone": 0,
            "excluded": 0,
            "analyzed": 0,
            "undo": None,
            "names": self._names_status(0),
            "backup_error": self.backup.error,
        }
        if self.store.empty():
            return out
        with self.store.tx() as c:
            if not self.job.running:
                self._reconcile(c)
                self.atelier.sync(c)
            rows = c.execute(
                "SELECT g.id, g.person, g.state, count(*) n, min(f.id) face, max(f.w * f.h) FROM grp g"
                " JOIN face f ON f.grp = g.id JOIN photo p ON p.id = f.photo WHERE p.missing = 0 GROUP BY g.id"
            ).fetchall()
            people: dict[int, dict] = {}
            for r in sorted(rows, key=lambda r: (r["state"] != "confirmed", -r["n"])):
                if r["person"] is None:
                    out["loose" if r["n"] > 1 else "lone"] += 1
                    continue
                p = people.setdefault(r["person"], {"groups": 0, "faces": 0, "to_confirm": 0, "face": r["face"]})
                p["groups"] += 1
                p["faces"] += r["n"]
                p["to_confirm"] += r["state"] != "confirmed"
            names = {r["id"]: r["name"] for r in c.execute("SELECT id, name FROM person")}
            out["people"] = sorted(
                ({"id": pid, "name": names[pid], **p} for pid, p in people.items()), key=lambda p: _key(p["name"])
            )
            out["excluded"] = c.execute(
                "SELECT count(*) FROM face f JOIN photo p ON p.id = f.photo"
                " WHERE f.excluded = 1 AND p.missing = 0 AND p.muted = 0"
            ).fetchone()[0]
            out["analyzed"] = c.execute("SELECT count(*) FROM photo WHERE missing = 0 AND checked <> ''").fetchone()[0]
            last = self.store.last_action(c)
            out["undo"] = last["summary"] if last else None
            add, remove = self._pending(c)
        out["names"] = self._names_status(len({p for p, _ in (*add, *remove)}))
        return out

    def look(self, row, among: Iterable[int] = ()) -> dict:
        """Visages d'une photo de la bibliothèque (`_look`) ; `off` : détection coupée, restent les noms gardés.
        `among` : personnes à privilégier (`_favour`)."""
        out = self._look(row)
        if self.store.empty():
            return out
        with self.store.tx() as c:
            off = bool(self.detection.off(c, [row]))
        if off:
            named = [f for f in out["faces"] if f["state"] == "confirmed" and not f["excluded"]]
            return {**out, "status": "off", "error": None, "faces": named}
        if out["status"] == "done" and not all(f["excluded"] or f["group"] for f in out["faces"]):
            return {**out, "status": "new", "faces": []}  # réactivée : ses visages attendent la prochaine analyse
        if among and out["status"] == "done":
            with self.store.tx() as c:
                self._favour(c, out["faces"], set(among))
        return out

    def _favour(self, c: sqlite3.Connection, faces: list[dict], among: set[int]) -> None:
        """Visages d'une photo sans nom, ou au nom douteux : celle des personnes `among` qui ressemble le plus à chacun
        lui est proposée, toujours comme douteuse. Un nom confirmé ou sûr ne change pas. Rien n'est enregistré."""
        todo = {f["id"]: f for f in faces if not f["excluded"] and f["state"] in (None, "guess")}
        taken = {f["person"]["id"] for f in faces if f["id"] not in todo and f["person"]}
        groups: dict[int, list[sqlite3.Row]] = defaultdict(list)
        for r in c.execute(
            "SELECT f.id, f.grp, f.vector, n.id who, n.name FROM face f JOIN grp g ON g.id = f.grp"
            " JOIN person n ON n.id = g.person WHERE g.state = 'confirmed'"
        ):
            if r["who"] in among and r["who"] not in taken:
                groups[r["grp"]].append(r)
        if not todo or not groups:
            return
        marks = _marks(list(todo))
        vectors = {
            r["id"]: np.frombuffer(r["vector"], np.float32)
            for r in c.execute(f"SELECT id, vector FROM face WHERE id IN ({marks})", list(todo))
        }
        no = {(r["face"], r["person"]) for r in c.execute("SELECT face, person FROM refusal")}
        # Séparé par l'utilisateur d'un groupe de cette personne ; un visage à nommer est son propre nœud (négatif).
        node = {r["id"]: g for g, members in groups.items() for r in members} | {f: -f for f in todo}
        for a, b in self._apart_pairs(c, node):
            if min(a, b) < 0 < max(a, b):
                no.add((-min(a, b), groups[max(a, b)][0]["who"]))
        sums = np.array([np.sum([np.frombuffer(r["vector"], np.float32) for r in m], axis=0) for m in groups.values()])
        counts = np.array([len(m) for m in groups.values()], np.float32)
        sim = cluster.similarity(np.array([vectors[f] for f in todo]), np.ones(len(todo), np.float32), sums, counts)
        ranked = sorted(
            (-float(sim[i, j]), f, m[0]["who"], m[0]["name"])
            for i, f in enumerate(todo)
            for j, m in enumerate(groups.values())
            if sim[i, j] >= AMONG and (f, m[0]["who"]) not in no
        )
        found: dict[int, dict] = {}
        for _, f, who, name in ranked:  # une personne n'est qu'une fois sur une photo : au plus ressemblant
            if f not in found and who not in taken:
                found[f] = {"id": who, "name": name}
                taken.add(who)
        for f, face in todo.items():
            if f in found:
                face |= {"state": "guess", "person": found[f]}
            elif face["person"] and face["person"]["id"] in taken:
                face |= {"state": None, "person": None}

    def _look(self, row) -> dict:
        """Visages d'une photo de la bibliothèque (`row` : `id`, `rel_path`, `size`, `mtime_ns`) et ce qu'on sait d'eux,
        cadres dans le repère de l'image affichée. `status` : `done`, `waiting` (analyse en cours), `new` (jamais
        analysée, ou image remplacée depuis), `error`. Ne lance rien."""
        waiting = self.job.running and row.id in self.job.photos
        out = {"status": "waiting" if waiting else "new", "error": None, "rotate": 0, "faces": []}
        if any(f.startswith(f"{row.rel_path} : ") for f in self.job.failed):
            out |= {"status": "error", "error": "photo illisible"}
        elif self.job.error and row.id in self.job.photos:  # modèles impossibles à télécharger, par exemple
            out |= {"status": "error", "error": self.job.error}
        if self.store.empty():
            return out
        with self.store.tx() as c:
            mine = c.execute("SELECT * FROM photo WHERE pid = ? AND missing = 0", (row.id,)).fetchone()
            lost = c.execute("SELECT 1 FROM photo WHERE missing = 1 AND atelier IS NULL LIMIT 1").fetchone()
        if mine is None and lost is None:
            return out
        turned = None  # orientation donnée à la photo depuis l'analyse : ses cadres tournent avec elle
        if not self._known(row):
            try:
                sig, turned = engine.fingerprint(self.library / row.rel_path)
            except Exception:  # noqa: BLE001 - fichier absent ou illisible
                return out
            if mine is None or not mine["checked"] or mine["sig"] != sig:
                return out
        with self.store.tx() as c:
            mine = c.execute("SELECT id, orientation FROM photo WHERE pid = ? AND missing = 0", (row.id,)).fetchone()
            faces = self.atelier._faces(c, mine["id"])
        if waiting and not all(f["excluded"] or f["group"] for f in faces):
            return out
        if turned is not None:
            for f in faces:
                f["box"] = list(engine.reoriented(tuple(f["box"]), mine["orientation"], turned))
        return {**out, "status": "done", "error": None, "faces": faces}

    def person(self, person: int) -> dict:
        with self._read() as c:
            row = c.execute("SELECT id, name FROM person WHERE id = ?", (person,)).fetchone()
            if row is None:
                raise LookupError("personne introuvable")
            return {"id": row["id"], "name": row["name"], "groups": self._groups(c, "g.person = ?", (person,))}

    def loose(self, lone: bool) -> list[dict]:
        """Groupes sans personne : de plusieurs visages (« À rattacher »), ou d'un seul (« Visages sans nom »)."""
        if self.store.empty():
            return []
        with self._read() as c:
            return [g for g in self._groups(c, "g.person IS NULL") if (len(g["faces"]) == 1) == lone]

    def review(self, uids: set[str] | None) -> list[dict]:
        """Tout ce qui attend une réponse : groupes à confirmer et sans personne, isolés compris. `uids` : seulement les
        groupes qui ont un visage sur ces photos, montré d'abord ; ils restent entiers."""
        if self.store.empty():
            return []
        with self._read() as c:
            groups = self._groups(c, "g.state IS NOT 'confirmed'")
        if uids is None:
            return groups
        groups = [g for g in groups if any(f["uid"] in uids for f in g["faces"])]
        for g in groups:
            g["faces"].sort(key=lambda f: f["uid"] not in uids)
        return groups

    def excluded(self) -> list[dict]:
        if self.store.empty():
            return []
        with self._read() as c:
            rows = c.execute(
                "SELECT f.id, p.pid, p.atelier FROM face f JOIN photo p ON p.id = f.photo"
                " WHERE f.excluded = 1 AND p.missing = 0 AND p.muted = 0 ORDER BY f.id DESC"
            ).fetchall()
            return self._dress(rows)

    def _read(self):
        if self.store.empty():
            raise LookupError("aucune photo analysée")
        return self.store.tx()

    def _groups(self, c: sqlite3.Connection, where: str, args: tuple = ()) -> list[dict]:
        rows = c.execute(
            "SELECT f.id, p.pid, p.atelier, g.id grp, g.state, g.person, w.name person_name, g.guess, n.name guess_name"
            " FROM grp g JOIN face f ON f.grp = g.id JOIN photo p ON p.id = f.photo"
            " LEFT JOIN person w ON w.id = g.person LEFT JOIN person n ON n.id = g.guess"
            f" WHERE p.missing = 0 AND {where}",
            args,
        ).fetchall()
        faces = {f["id"]: f for f in self._dress(rows)}
        out: dict[int, dict] = {}
        for r in rows:
            g = out.setdefault(
                r["grp"],
                {
                    "id": r["grp"],
                    "state": r["state"],
                    "person": {"id": r["person"], "name": r["person_name"]} if r["person"] else None,
                    "guess": {"id": r["guess"], "name": r["guess_name"]} if r["guess"] else None,
                    "faces": [],
                },
            )
            g["faces"].append(faces[r["id"]])
        for g in out.values():
            g["faces"].sort(key=lambda f: (f["taken_at"] is None, f["taken_at"] or "", f["id"]))
            years = [f["year"] for f in g["faces"] if f["year"]]
            g["years"] = [min(years), max(years)] if years else None
        # À vérifier d'abord, puis les plus gros.
        return sorted(out.values(), key=lambda g: (g["state"] == "confirmed", -len(g["faces"]), g["id"]))

    def _dress(self, rows: list[sqlite3.Row]) -> list[dict]:
        """Visages avec la photo d'où ils viennent."""
        photos = {}
        with self.db.session() as s:
            for ids in _chunks({r["pid"] for r in rows}):
                for p in s.execute(select(Photo.id, Photo.uid, Photo.year, Photo.taken_at).where(Photo.id.in_(ids))):
                    photos[p.id] = p
        return [
            {
                "id": r["id"],
                "uid": p.uid if p else None,
                "year": p.year if p else None,
                "taken_at": p.taken_at.isoformat() if p and p.taken_at else None,
                "atelier": {"id": photo_id(r["atelier"]), "lot": r["atelier"].split("/")[0]} if r["atelier"] else None,
            }
            for r in rows
            for p in (photos.get(r["pid"]),)
        ]

    def cut(self, group: int) -> list[int]:
        """Coupure proposée : les visages qui formeraient le nouveau groupe."""
        with self._read() as c:
            faces = self._faces(c, group)
        if not faces:
            raise LookupError("groupe introuvable")
        side = cluster.halves(np.array([np.frombuffer(r["vector"], np.float32) for r in faces]))
        return [r["id"] for r, out in zip(faces, side, strict=True) if out]

    # --- vignettes ---

    def _crop(self, face: int) -> Path:
        return self.crops / f"{face // 1000}" / f"{face}.jpg"

    def _save_crop(self, face: int, data: bytes) -> None:
        path = self._crop(face)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        fsutil.replace(tmp, path)

    def image(self, face: int) -> Path:
        """Vignette d'un visage, refaite d'après la photo si elle manque (PC réinstallé)."""
        with self._read() as c:
            row = c.execute(
                "SELECT f.x, f.y, f.w, f.h, p.rel, p.orientation, p.atelier FROM face f JOIN photo p ON p.id = f.photo"
                " WHERE f.id = ?",
                (face,),
            ).fetchone()
        if row is None:
            raise LookupError("visage introuvable")
        path = self._crop(face)
        if not path.is_file():
            folder = self.library
            if row["atelier"]:
                folder = self.atelier.atelier.root / row["atelier"].split("/")[0]
            src = folder / row["rel"]
            if not src.is_file():
                raise LookupError("photo introuvable")
            self._save_crop(face, engine.recrop(src, tuple(row)[:4], row["orientation"]))
        return path

    # --- noms dans les photos ---

    def _pending(self, c: sqlite3.Connection) -> tuple[dict[tuple[int, str], int], dict[tuple[int, str], int]]:
        """Ce qui reste à écrire : (photo, nom) -> photo de l'index, à ajouter et à retirer. Un nom retiré à la main
        après coup, ou par l'historique, n'est pas remis."""
        wanted = {
            (r["photo"], r["name"]): r["pid"]
            for r in c.execute(
                "SELECT DISTINCT f.photo, n.name, p.pid FROM face f JOIN grp g ON g.id = f.grp"
                " JOIN person n ON n.id = g.person JOIN photo p ON p.id = f.photo"
                " WHERE g.state = 'confirmed' AND p.missing = 0 AND p.atelier IS NULL"
            )
        }
        written = {
            (r["photo"], r["name"]): r["pid"]
            for r in c.execute(
                "SELECT w.photo, w.name, p.pid FROM written w JOIN photo p ON p.id = w.photo WHERE p.missing = 0"
            )
        }
        add = {k: pid for k, pid in wanted.items() if k not in written}
        remove = {k: pid for k, pid in written.items() if k not in wanted}
        tags = {pid: {_key(n) for n in names} for pid, names in self._tags({*add.values(), *remove.values()}).items()}
        return (
            {k: pid for k, pid in add.items() if _key(k[1]) not in tags.get(pid, ())},
            remove,
        )

    def _names_status(self, pending: int) -> dict:
        return {
            "pending": pending,
            "writing": self._write_thread is not None and self._write_thread.is_alive(),
            "error": self._write_error,
            "failed": len(self._write_failed),
        }

    def _kick(self, user: str | None) -> None:
        with self._write_lock:
            self._username = user
            self._write_failed = {}
            if self._write_thread is not None and self._write_thread.is_alive():
                self._write_again = True
                return
            self._write_again = False
            self._write_thread = threading.Thread(target=self._write_loop, name="galadriel-names", daemon=True)
            self._write_thread.start()

    def _write_loop(self) -> None:
        self._write_error = None
        while not self._closing.is_set():
            try:
                more = self._write_names()
            except BlockingIOError:  # scan ou autre écriture en cours : la bibliothèque se libérera
                self._closing.wait(1)
                continue
            except Exception as e:  # noqa: BLE001 - rapporté à l'écran ; reprend à la prochaine action
                log.exception("écriture des noms en échec")
                self._write_error = str(e)
                more = False
            with self._write_lock:
                if not more and not self._write_again:
                    self._write_thread = None
                    return
                self._write_again = False

    def _write_names(self) -> bool:
        """Écrit un nom sur ses photos (ou le retire) ; faux s'il n'y a plus rien à faire. Chaque écriture est inscrite
        à l'historique de la bibliothèque, comme un tag posé à la main."""
        with self.store.tx() as c:
            self._reconcile(c)
            add, remove = self._pending(c)
            add = {k: v for k, v in add.items() if k not in self._write_failed}
            remove = {k: v for k, v in remove.items() if k not in self._write_failed}
        for todo, adding in ((remove, False), (add, True)):  # retirer d'abord : un nom corrigé n'est jamais en double
            if not todo:
                continue
            name = min(n for _, n in todo)
            batch = dict([(photo, pid) for (photo, n), pid in todo.items() if n == name][: writer.MAX_PHOTOS])
            tags = self._tags(batch.values())
            # l'orthographe exacte du tag présent, sinon exiftool ne le retirerait pas
            present = {pid: next((t for t in names if _key(t) == _key(name)), None) for pid, names in tags.items()}
            targets = {ph: pid for ph, pid in batch.items() if (present.get(pid) is None) == adding}
            errors: dict[int, str] = {}
            if targets:
                verb = "ajouté sur" if adding else "retiré de"
                summary = f"Personnes : {name} {verb} {_plural(len(targets), 'photo')}"
                tag = [(TagCategory.PERSON, name)]
                if not adding:
                    tag = [(TagCategory.PERSON, t) for t in sorted({present[p] for p in targets.values()})]
                result = writer.apply_tags(
                    self.db, self.library, list(targets.values()),
                    add=tag if adding else [], remove=[] if adding else tag,
                    journal=self._journal(self._username, summary),
                )  # fmt: skip
                errors = self._failures(result, targets)
            with self.store.tx() as c:
                for ph in batch:
                    if ph in errors:
                        self._write_failed[(ph, name)] = errors[ph]
                    elif not adding:
                        c.execute("DELETE FROM written WHERE photo = ? AND name = ?", (ph, name))
                    elif ph in targets:
                        c.execute("INSERT OR IGNORE INTO written VALUES (?, ?)", (ph, name))
            self.backup.soon()
            return True
        return False

    def _failures(self, result: writer.WriteResult, targets: dict[int, int]) -> dict[int, str]:
        if not result.failed:
            return {}
        why = {f["uid"]: f["error"] for f in result.failed}
        with self.db.session() as s:
            uid = dict(s.execute(select(Photo.id, Photo.uid).where(Photo.id.in_(targets.values()))).tuples())
        return {ph: why[uid[pid]] for ph, pid in targets.items() if uid.get(pid) in why}


def _match(old: list[np.ndarray], new: list[np.ndarray]) -> dict[int, int]:
    """Nouveau visage -> ancien visage de la même photo, du plus sûr au moins sûr."""
    pairs = sorted(((float(n @ o), i, j) for i, n in enumerate(new) for j, o in enumerate(old)), reverse=True)
    out: dict[int, int] = {}
    for score, i, j in pairs:
        if score >= SAME_FACE and i not in out and j not in out.values():
            out[i] = j
    return out
