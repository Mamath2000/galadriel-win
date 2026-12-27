"""Corbeille de la bibliothèque : ce qu'une suppression ou un scan en a retiré, consultable, vidée à la demande.

Deux sortes d'entrées, toutes deux des opérations du journal (`library_op`), donc sans table de plus :

- **supprimées dans GalWin** (`delete_folder`, `delete_photos`) : les fichiers sont dans
  `<bibliothèque>/.galadriel/corbeille/<jeton>/<chemin>` ; restaurer = annuler l'opération ;
- **disparues** (`missing`) : un scan ne les a plus trouvées, elles ont été supprimées hors de GalWin. Il n'y a pas de
  fichier à garder, seulement une fiche (chemin, date, description, lieu, tags) et la miniature : rien à restaurer.

Les miniatures sont mises de côté dans `state/corbeille/<jeton>/`, pas laissées avec les autres : l'identifiant d'une
photo est l'empreinte de son chemin, une nouvelle photo du même nom prendrait la place de l'ancienne.

Dans GalWin, rien n'expire : seul le propriétaire vide la corbeille (`LibraryOps.empty_trash`).
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import stat
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import fsutil
from ..db import Database
from ..db.models import LibraryOp, OpStatus, Photo
from . import thumbs

log = logging.getLogger("galadriel.trash")

TRASH = ".galadriel/corbeille"
DELETES = ("delete_folder", "delete_photos")
MISSING = "missing"
LISTED = 2000  # photos décrites par entrée ; `count` donne toujours le vrai nombre
_TOKEN = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")


def new_token() -> str:
    return f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


def _content(op: LibraryOp) -> tuple[str, list[dict]]:
    """Jeton et photos (`uid`, `rel`, et la fiche des disparues) d'une entrée."""
    data = json.loads(op.data or "{}")
    if op.kind == MISSING:
        found = data.get("missing") or {}
        return found.get("trash", ""), found.get("photos", [])
    deleted = data.get("deleted") or {}
    pairs = zip(deleted.get("uids", []), deleted.get("photos", []), strict=False)
    return deleted.get("trash", ""), [{"uid": uid, "rel": rel} for uid, rel in pairs]


def _erase(folder: Path) -> None:
    """Supprime un dossier de la corbeille, fichiers en lecture seule compris (Windows refuse sinon)."""

    def writable(_func, path, _exc) -> None:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        os.rmdir(path) if os.path.isdir(path) else fsutil.unlink(path)

    if folder.is_dir():
        shutil.rmtree(folder, onerror=writable)


class Trash:
    def __init__(self, db: Database, library: Path, thumbs_root: Path, cards: Path):
        self.db = db
        self.library = library
        self.thumbs = thumbs_root
        self.cards = cards  # miniatures de ce qui est dans la corbeille

    def files(self, token: str) -> Path:
        return self.library / TRASH / token

    # --- entrées ---

    @staticmethod
    def pending(s: Session) -> list[LibraryOp]:
        """Ce qui est dans la corbeille, le plus récent d'abord."""
        return list(
            s.scalars(
                select(LibraryOp)
                .where(
                    LibraryOp.kind.in_([*DELETES, MISSING]),
                    LibraryOp.status == OpStatus.DONE,
                    LibraryOp.purged.is_(False),
                )
                .order_by(LibraryOp.id.desc())
            )
        )

    @staticmethod
    def _without_returned(s: Session, photos: list[dict]) -> list[dict]:
        """Les disparues, sans celles qui sont revenues depuis à la même place (remises dans l'Explorateur)."""
        here: dict[str, tuple[int, int]] = {}
        rels = [p["rel"] for p in photos]
        for i in range(0, len(rels), 500):
            q = select(Photo.rel_path, Photo.size, Photo.mtime_ns).where(Photo.rel_path.in_(rels[i : i + 500]))
            here |= {rel: (size, mtime) for rel, size, mtime in s.execute(q)}
        return [p for p in photos if here.get(p["rel"]) != (p["size"], p["mtime_ns"])]

    def entries(self) -> list[dict]:
        out = []
        with self.db.session() as s:
            for op in self.pending(s):
                token, photos = _content(op)
                size = 0
                if op.kind == MISSING:
                    photos = self._without_returned(s, photos)
                    if not photos:
                        continue
                else:
                    for root, _dirs, names in os.walk(self.files(token)):
                        size += sum(os.path.getsize(os.path.join(root, n)) for n in names)
                out.append(
                    {
                        "id": op.id,
                        "kind": op.kind,
                        "summary": op.summary,
                        "user": op.username,
                        "created_at": op.created_at.isoformat(),
                        "restorable": op.kind != MISSING,
                        "count": len(photos),
                        "size": size,
                        "photos": [{k: v for k, v in p.items() if k != "mtime_ns"} for p in photos[:LISTED]],
                    }
                )
        return out

    def locate(self) -> tuple[dict[tuple[int, int], dict], dict[str, dict]]:
        """Où trouver la miniature d'une photo qui n'est plus dans la bibliothèque : par taille et date de fichier (elle
        a pu être renommée avant d'être supprimée), sinon par chemin. Valeurs : `{trash: opération, uid}`."""
        by_file: dict[tuple[int, int], dict] = {}
        by_path: dict[str, dict] = {}
        with self.db.session() as s:
            for op in self.pending(s):
                token, photos = _content(op)
                for p in photos:
                    ref = {"trash": op.id, "uid": p["uid"]}
                    by_path.setdefault(p["rel"], ref)
                    if op.kind == MISSING:
                        by_file.setdefault((p["size"], p["mtime_ns"]), ref)
                        continue
                    try:
                        st = (self.files(token) / p["rel"]).stat()
                    except OSError:
                        continue
                    by_file.setdefault((st.st_size, st.st_mtime_ns), ref)
        return by_file, by_path

    # --- disparues ---

    def record_missing(self, s: Session, photos: list[dict]) -> tuple[int, str]:
        """Inscrit au journal les photos qu'un scan ne trouve plus. Rend l'opération et son jeton ; les miniatures sont
        mises de côté ensuite, une fois la transaction validée (`keep_thumbs`)."""
        n, token, at = len(photos), new_token(), datetime.now().replace(microsecond=0)
        op = LibraryOp(
            kind=MISSING,
            status=OpStatus.DONE,
            summary=f"{n} photos disparues du PC" if n > 1 else f"Photo disparue du PC : {photos[0]['rel']}"[:500],
            created_at=at,
            finished_at=at,
            data=json.dumps({"missing": {"trash": token, "photos": photos}}, ensure_ascii=False),
        )
        s.add(op)
        s.flush()
        return op.id, token

    # --- miniatures ---

    def keep_thumbs(self, token: str, uids: Iterable[tuple[str, str]]) -> None:
        """Met de côté des miniatures : identifiant dans la bibliothèque, identifiant dans la corbeille."""
        self._move_thumbs(self.thumbs, self.cards / token, uids)

    def give_back_thumbs(self, token: str, uids: Iterable[str]) -> None:
        """Restauration : les miniatures reprennent leur place, sauf si elle est prise."""
        if not _TOKEN.fullmatch(token):
            return
        self._move_thumbs(self.cards / token, self.thumbs, ((u, u) for u in uids))
        _erase(self.cards / token)

    @staticmethod
    def _move_thumbs(src_root: Path, dst_root: Path, uids: Iterable[tuple[str, str]]) -> None:
        for old, new in uids:
            for size in thumbs.SIZES:
                src, dst = thumbs.thumb_path(src_root, old, size), thumbs.thumb_path(dst_root, new, size)
                try:
                    if src.is_file() and not dst.exists():
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        fsutil.replace(src, dst)
                except OSError:  # une miniature ne vaut pas l'échec d'une suppression ou d'un scan
                    log.exception("corbeille : miniature %s non déplacée", src)

    def thumb(self, op_id: int, uid: str, size: int) -> Path | None:
        """Miniature d'une photo de la corbeille, refaite au besoin d'après le fichier (suppression d'avant la
        corbeille consultable, miniature jamais faite)."""
        with self.db.session() as s:
            op = s.get(LibraryOp, op_id)
            if op is None or op.purged or op.status is not OpStatus.DONE or op.kind not in (*DELETES, MISSING):
                return None
            token, photos = _content(op)
            missing = op.kind == MISSING
        rel = next((p["rel"] for p in photos if p["uid"] == uid), None)
        if rel is None or not _TOKEN.fullmatch(token):
            return None
        path = thumbs.thumb_path(self.cards / token, uid, size)
        if not path.is_file() and not missing:
            try:
                thumbs.make_thumbs(self.files(token) / rel, self.cards / token, uid)
            except Exception as e:  # noqa: BLE001 - fichier illisible : pas de miniature
                log.warning("corbeille : miniature impossible pour %s (%s)", rel, e)
        return path if path.is_file() else None

    # --- vidage ---

    def erase(self, op: LibraryOp) -> int:
        """Supprime pour de bon les fichiers et les miniatures d'une entrée. Rend le nombre de ses photos."""
        token, photos = _content(op)
        if not _TOKEN.fullmatch(token):  # jamais la corbeille entière, ni un dossier d'ailleurs
            raise ValueError(f"jeton de corbeille inattendu : {token!r}")
        _erase(self.files(token))
        _erase(self.cards / token)
        return len(photos)
