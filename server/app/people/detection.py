"""Détection coupée, par dossier et par photo (homelab#533).

Un dossier suit son parent et une photo suit son dossier, sauf réglage contraire. Le réglage d'un dossier est rangé
sous son identité stable (`.galadriel.json`), celui d'une photo avec elle : les deux suivent un renommage, un
déplacement et une reconstruction de l'index. `photo.muted` est l'état qui en découle, tenu à jour par `refresh`.

Sur une photo coupée, rien n'est cherché ; ses visages non identifiés sont cachés (`excluded = 2`), ses noms confirmés
restent, sauf demande contraire (`forget`). Réactivée, elle retrouve ses visages à la prochaine analyse.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from typing import TYPE_CHECKING

from sqlalchemy import select

from ..db.models import Folder, Photo
from ..library import folder_meta
from ..video import is_video
from . import engine

if TYPE_CHECKING:
    from .service import People

HIDDEN = 2  # `face.excluded` : caché parce que la détection est coupée (1 : exclu par l'utilisateur)


def parent(rel: str) -> str:
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


def folder_off(rel: str, own: dict[str, bool]) -> bool:
    """Détection coupée dans ce dossier : son réglage, sinon celui du parent le plus proche qui en a un."""
    while rel not in own:
        if not rel:
            return False
        rel = parent(rel)
    return own[rel]


def _chunks(ids: Iterable, size: int = 500):
    ids = list(ids)
    for i in range(0, len(ids), size):
        yield ids[i : i + size]


class Detection:
    def __init__(self, people: People):
        self.people = people

    # --- lecture ---

    def folders(self, c: sqlite3.Connection) -> dict[str, bool]:
        """Réglages propres aux dossiers : chemin -> coupée. Un dossier disparu est ignoré."""
        rows = {r["uid"]: bool(r["off"]) for r in c.execute("SELECT uid, off FROM folder_detect")}
        out: dict[str, bool] = {}
        if rows:
            with self.people.db.session() as s:
                for uids in _chunks(rows):
                    for uid, rel in s.execute(select(Folder.uid, Folder.rel_path).where(Folder.uid.in_(uids))):
                        out[rel] = rows[uid]
        return out

    @staticmethod
    def photos(c: sqlite3.Connection) -> dict[int, bool]:
        """Réglages propres aux photos de la bibliothèque : identifiant dans l'index -> coupée."""
        return {
            r["pid"]: not r["detect"]
            for r in c.execute(
                "SELECT pid, detect FROM photo WHERE detect IS NOT NULL AND missing = 0 AND atelier IS NULL"
            )
        }

    def off(self, c: sqlite3.Connection, rows: Iterable) -> set[int]:
        """Parmi ces photos de l'index (`id`, `rel_path`), celles où la détection est coupée."""
        folders, photos = self.folders(c), self.photos(c)
        if not folders and not photos:
            return set()
        return {r.id for r in rows if photos.get(r.id, folder_off(parent(r.rel_path), folders))}

    def view(self, rows: list) -> dict[int, dict]:
        """Pour l'écran « Modifier le dossier » : état de chaque photo, visages visibles et noms confirmés."""
        blank = {"off": False, "own": None, "status": "new", "faces": 0, "names": []}
        if self.people.store.empty():
            return {r.id: dict(blank) for r in rows}
        with self.people.store.tx() as c:
            if not self.people.job.running:
                self.people._reconcile(c)
            off, own = self.off(c, rows), self.photos(c)
            out = {r.id: {**blank, "off": r.id in off, "own": own.get(r.id), "names": []} for r in rows}
            seen = c.execute(
                "SELECT p.pid, p.checked, f.id face, f.excluded, f.grp, g.state, n.name FROM photo p"
                " LEFT JOIN face f ON f.photo = p.id LEFT JOIN grp g ON g.id = f.grp"
                " LEFT JOIN person n ON n.id = g.person WHERE p.missing = 0 AND p.atelier IS NULL ORDER BY f.x"
            ).fetchall()
        waiting = set()
        for r in seen:
            if (d := out.get(r["pid"])) is None:
                continue
            if r["checked"]:
                d["status"] = "done"
            if r["face"] is None or r["excluded"]:
                continue
            if r["grp"] is None:
                waiting.add(r["pid"])  # réactivée : ses visages attendent d'être regroupés
            d["faces"] += 1
            if r["state"] == "confirmed" and r["name"] not in d["names"]:
                d["names"].append(r["name"])
        for pid in waiting:
            out[pid]["status"] = "new"
        return out

    def question(self, *, photo_ids: list[int] | None = None, folder: str | None = None) -> dict:
        """Personnes identifiées sur les photos qu'on s'apprête à couper : ces photos, ou celles d'un dossier (`folder`,
        chemin) et des sous-dossiers qui le suivent. `photos` : identifiants de celles qui portent un nom."""
        if self.people.store.empty():
            return {"names": [], "photos": []}
        with self.people.store.tx() as c:
            if not self.people.job.running:
                self.people._reconcile(c)
            rows = c.execute(
                "SELECT DISTINCT p.pid, p.rel, p.muted, p.detect, n.name FROM photo p JOIN face f ON f.photo = p.id"
                " JOIN grp g ON g.id = f.grp JOIN person n ON n.id = g.person"
                " WHERE g.state = 'confirmed' AND f.excluded = 0 AND p.missing = 0 AND p.atelier IS NULL"
            ).fetchall()
            own = {**self.folders(c), **({folder: True} if folder is not None else {})}
        chosen = set(photo_ids or [])
        names: dict[str, set[int]] = defaultdict(set)
        for r in rows:
            if r["muted"]:
                continue
            if folder is not None:
                at = parent(r["rel"])
                inside = at == folder or not folder or at.startswith(f"{folder}/")
                # les photos du dossier lui-même perdent leur réglage propre ; plus bas, il est respecté
                if not inside or not folder_off(at, own) or (at != folder and r["detect"] is not None):
                    continue
            elif r["pid"] not in chosen:
                continue
            names[r["name"]].add(r["pid"])
        return {
            "names": [{"name": n, "photos": len(names[n])} for n in sorted(names, key=str.casefold)],
            "photos": sorted(set().union(*names.values())),
        }

    # --- état qui découle des réglages ---

    def refresh(self, c: sqlite3.Connection) -> bool:
        """Met `photo.muted` à jour (réglage changé, photo déplacée). Rend vrai si quelque chose a changé."""
        folders = self.folders(c)
        changed = False
        for r in c.execute("SELECT id, rel, detect, muted FROM photo WHERE missing = 0 AND atelier IS NULL").fetchall():
            off = (not r["detect"]) if r["detect"] is not None else folder_off(parent(r["rel"]), folders)
            if off == bool(r["muted"]):
                continue
            changed = True
            c.execute("UPDATE photo SET muted = ? WHERE id = ?", (int(off), r["id"]))
            if not off:
                c.execute("UPDATE face SET excluded = 0 WHERE photo = ? AND excluded = ?", (r["id"], HIDDEN))
        return changed

    @staticmethod
    def hide(c: sqlite3.Connection) -> None:
        """Sur une photo coupée, seuls les visages identifiés restent."""
        c.execute(
            "UPDATE face SET grp = NULL, excluded = ? WHERE excluded = 0"
            " AND photo IN (SELECT id FROM photo WHERE muted = 1)"
            " AND (grp IS NULL OR grp NOT IN (SELECT id FROM grp WHERE state = 'confirmed'))",
            (HIDDEN,),
        )

    # --- modification ---

    def save(
        self,
        folders: dict[str, bool],
        photos: dict[int, tuple[bool, str]],
        forget: list[int],
        user: str | None,
    ) -> int:
        """Applique des réglages en une action annulable ; rend son numéro. `folders` : chemin -> coupée ; `photos` :
        identifiant -> (coupée, dossier où elle sera) ; `forget` : photos coupées dont les noms sont retirés."""
        p = self.people
        if p.store.empty():
            p.backup.restore()
        if folders:  # l'identité du dossier, créée au besoin
            with p.db.session() as s:
                folder_meta.sync(s, p.library, folders)
        with p.store.tx() as c:
            p._reconcile(c)
            known = {r["pid"] for r in c.execute("SELECT pid FROM photo WHERE missing = 0 AND atelier IS NULL")}
        self._remember([pid for pid in photos if pid not in known])
        with p.store.action("") as (c, text):
            own = self.folders(c)
            uids = self._uids(folders)
            for rel in sorted(folders, key=lambda r: (r.count("/"), r)):  # un parent avant ses sous-dossiers
                own.pop(rel, None)
                if rel in uids and folder_off(parent(rel), own if rel else {}) == folders[rel]:
                    c.execute("DELETE FROM folder_detect WHERE uid = ?", (uids[rel],))
                elif rel in uids:
                    own[rel] = folders[rel]
                    c.execute(
                        "INSERT INTO folder_detect (uid, off) VALUES (?, ?)"
                        " ON CONFLICT (uid) DO UPDATE SET off = excluded.off",
                        (uids[rel], int(folders[rel])),
                    )
            for r in c.execute("SELECT id, rel FROM photo WHERE detect IS NOT NULL AND atelier IS NULL").fetchall():
                if parent(r["rel"]) in folders:  # le dossier vient d'être réglé : ses photos le suivent de nouveau
                    c.execute("UPDATE photo SET detect = NULL WHERE id = ?", (r["id"],))
            for pid, (off, rel) in photos.items():
                same = folder_off(rel, own) == off
                c.execute(
                    "UPDATE photo SET detect = ? WHERE pid = ? AND missing = 0 AND atelier IS NULL",
                    (None if same else int(not off), pid),
                )
            self.refresh(c)
            for ids in _chunks(forget):
                c.execute(
                    f"UPDATE face SET grp = NULL, excluded = {HIDDEN} WHERE excluded = 0 AND photo IN (SELECT id"
                    f" FROM photo WHERE muted = 1 AND missing = 0 AND pid IN ({','.join('?' * len(ids))}))",
                    ids,
                )
            p.settle(c)
            text[0] = "Détection des personnes : réglages modifiés"
            action = p.store.last_action(c)["id"]
        p._changed(text[0], user)
        return action

    def _uids(self, rels: Iterable[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        with self.people.db.session() as s:
            for part in _chunks(rels):
                q = select(Folder.rel_path, Folder.uid).where(Folder.rel_path.in_(part), Folder.uid.is_not(None))
                out.update({rel: uid for rel, uid in s.execute(q)})
        return out

    def _remember(self, pids: list[int]) -> None:
        """Photos jamais analysées qui reçoivent un réglage : reconnues ensuite à leur image. `checked` vide : elles
        restent à analyser."""
        p = self.people
        with p.db.session() as s:
            rows = [
                r
                for ids in _chunks(pids)
                for r in s.execute(
                    select(Photo.id, Photo.rel_path, Photo.size, Photo.mtime_ns).where(Photo.id.in_(ids))
                )
            ]
        for r in rows:
            if is_video(r.rel_path):
                continue  # aucun visage n'y est cherché
            sig, orientation = engine.fingerprint(p.library / r.rel_path)
            with p.store.tx() as c:
                c.execute(
                    "INSERT INTO photo (pid, rel, size, mtime_ns, sig, orientation, checked) VALUES (?,?,?,?,?,?,'')",
                    (r.id, r.rel_path, r.size, r.mtime_ns, sig, orientation),
                )
