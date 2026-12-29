"""Publication de la bibliothèque vers le serveur (homelab#508), côté moteur local de GalWin (`editor`).

Les fichiers passent par Syncthing (dossier de la bibliothèque, envoi seul sur le PC, en pause hors publication) ;
le moteur ne fait que préparer et constater :

- `GET /api/library/publish` : l'aperçu, ce qui partira à la prochaine publication, par comparaison avec l'état de la
  dernière (`state/published.json`) : photos ajoutées, modifiées, supprimées, dossiers renommés (suivis par leur
  `.galadriel.json`, homelab#509). Sans publication passée, tout est « ajouté ». `folders` : les dossiers jamais publiés
  et ceux qui ont changé depuis, pour le dire avant de les partager (homelab#519) ;
- `GET /api/library/publish/photos` : les photos de cet aperçu, nommées, pour les montrer avant de publier ; la
  miniature d'une photo supprimée vient de la corbeille (`library/trash.py`) ;
- `POST /api/library/publish/prepare` : chaque dossier reçoit son `.galadriel.json` (le serveur doit connaître
  l'identité d'un dossier avant qu'il soit renommé), puis l'état de la bibliothèque est noté
  (`state/publishing.json`) ;
- `POST /api/library/publish/done` : une fois Syncthing à jour, l'état noté devient celui de la dernière publication.
  Ce qui a changé entre-temps reste dans l'aperçu suivant.

L'état de la dernière publication ne vaut que pour **un** serveur (homelab#518). Quand GalWin relie le PC, il dépose
`state/relinked.json` : ce que ce serveur a vraiment, et ce que ce PC lui avait publié. Au prochain aperçu, `rebase`
en fait le nouvel état : un serveur vide a tout à recevoir, un serveur retrouvé montre ce qui a changé pendant la
coupure. À la première publication qui suit, `aside` (réponse de `prepare`) nomme les fichiers que le serveur doit
ranger dans sa corbeille avant l'envoi : Syncthing a perdu l'historique des suppressions. Ce que ce PC n'a jamais
publié sur ce serveur n'est jamais retiré (`kept` : leur nombre).

Un dossier ou un fichier présent mais illisible n'est pas une suppression : il garde l'état de la dernière publication
(`settle`) et l'aperçu le nomme (`unreadable`).

Le reste (reprendre Syncthing, attendre, remettre en pause, demander le scan au serveur) est l'affaire de GalWin
(`client/galwin/publish.py`).
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from fastapi import APIRouter

from .. import fsutil
from ..db import Database
from ..images import IMAGE_EXTS, RAW_EXTS
from ..service import photo_id
from ..video import alone, is_video
from . import folder_meta, writer
from .trash import Trash

PUBLISHED = "published.json"
PUBLISHING = "publishing.json"
RELINKED = "relinked.json"  # déposé par GalWin quand le PC est relié (`client/galwin/relink.py`)
EXAMPLES = 8  # noms montrés par catégorie
LISTED = 2000  # photos nommées par catégorie (`/photos`) ; les nombres de l'aperçu, eux, sont complets
# ce que Syncthing ne publie pas (`app/sync/worker.py`, LIBRARY_IGNORES), et ses propres fichiers
_SKIP_NAMES = {"Thumbs.db", "desktop.ini", ".DS_Store", ".stignore", ".stfolder"}


def snapshot(library: Path) -> dict:
    """Fichiers publiés (`{chemin relatif: [taille, mtime_ns]}`), dossiers identifiés (`{identité: chemin}`), et chemins
    présents mais illisibles."""
    files: dict[str, list[int]] = {}
    folders: dict[str, str] = {}
    unreadable: list[str] = []

    def failed(e: OSError) -> None:
        unreadable.append(Path(e.filename or library).relative_to(library).as_posix())

    for root, dirs, names in os.walk(library, onerror=failed):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))  # `.galadriel/`, `.stversions/`, dossiers cachés
        rel_dir = Path(root).relative_to(library).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        for name in names:
            if (name.startswith(".") and name != folder_meta.META) or name in _SKIP_NAMES:
                continue
            if name.endswith((".tmp", "_exiftool_tmp")):
                continue
            try:
                st = os.stat(os.path.join(root, name))
            except OSError:
                unreadable.append(f"{rel_dir}/{name}" if rel_dir else name)
                continue
            files[f"{rel_dir}/{name}" if rel_dir else name] = [st.st_size, st.st_mtime_ns]
        if folder_meta.META in names and (meta := folder_meta.read(Path(root))) is not None:
            folders.setdefault(meta.id, rel_dir)
    return {"files": files, "folders": folders, "unreadable": unreadable}


def settle(published: dict | None, now: dict) -> dict:
    """`now`, où ce qui est illisible garde l'état de la dernière publication : ni supprimé, ni modifié."""
    tops = now.get("unreadable")
    if not tops or not published:
        return now

    def hidden(rel: str) -> bool:
        return any(top in (".", rel) or rel.startswith(top + "/") for top in tops)

    renames = _renames(published["folders"], now["folders"])
    files, folders = dict(now["files"]), dict(now["folders"])
    for old, sig in published["files"].items():
        if (rel := _rebase(old, renames)) not in files and hidden(rel):
            files[rel] = list(sig)
    for fid, old in published["folders"].items():
        if fid not in folders and hidden(rel := _rebase(old, renames)):
            folders[fid] = rel
    return {**now, "files": files, "folders": folders}


def _load(path: Path) -> dict | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("files"), dict) or not isinstance(raw.get("folders"), dict):
        return None
    return raw


def _renames(before: dict[str, str], after: dict[str, str]) -> list[tuple[str, str]]:
    """Dossiers renommés ou déplacés (même identité, autre chemin), les plus profonds d'abord."""
    moved = [(old, after[fid]) for fid, old in before.items() if fid in after and after[fid] != old]
    return sorted(moved, key=lambda m: -len(m[0]))


def _rebase(rel: str, renames: list[tuple[str, str]]) -> str:
    for old, new in renames:
        if old == "":
            return f"{new}/{rel}" if new else rel
        if rel.startswith(old + "/"):
            return new + rel[len(old) :]
    return rel


def _parents(rels: Iterable[str]) -> set[str]:
    """Les dossiers de ces fichiers et tous ceux qui les contiennent, racine (`""`) comprise."""
    out: set[str] = set()
    for rel in rels:
        while rel:
            rel = rel.rpartition("/")[0]
            if rel in out:
                break
            out.add(rel)
    return out


def _same(a: list[int], b: list[int]) -> bool:
    """Même taille, même date à 2 s près : un même fichier vu par deux systèmes de fichiers."""
    return a[0] == b[0] and abs(a[1] - b[1]) <= 2_000_000_000


def rebase(relinked: dict, now: dict) -> dict:
    """L'état de la dernière publication, refait d'après ce que le serveur a vraiment (`relinked` : `files` et `folders`
    du serveur, `known` : ce que ce PC lui avait publié). Un fichier que le PC n'a pas n'y entre que si c'est lui qui
    l'avait publié : il sera alors annoncé comme supprimé. Les autres restent sur le serveur, comptés dans `kept`."""
    known, cur = relinked.get("known") or {}, now["files"]
    ours = set(relinked["folders"]) & set(now["folders"])  # dossiers reconnus par leur identité
    paths = {relinked["folders"][fid] for fid in ours}
    renames = _renames(relinked["folders"], now["folders"])
    files: dict[str, list[int]] = {}
    kept = 0
    for rel, sig in relinked["files"].items():
        here = cur.get(rel)
        moved = cur.get(_rebase(rel, renames))
        if here is not None and _same(sig, here):
            files[rel] = list(here)
        elif moved is not None and _same(sig, moved):
            files[rel] = list(moved)
        elif rel in known or (here is not None and rel.rpartition("/")[0] in paths):
            files[rel] = list(sig)
        else:
            kept += 1
    return {
        "files": files,
        "folders": relinked["folders"],
        "published_at": relinked.get("published_at"),
        "aside": True,
        "kept": kept,
    }


def to_put_aside(published: dict | None, now: dict) -> dict[str, list[int]]:
    """Première publication après une liaison : les fichiers du serveur que le PC n'a plus à ce chemin, ou a changés."""
    if not published or not published.get("aside"):
        return {}
    cur = now["files"]
    return {r: sig for r, sig in published["files"].items() if r not in cur or not _same(sig, cur[r])}


def photos(rels: Iterable[str]) -> list[str]:
    """Les photos et les vidéos parmi ces fichiers : un RAW suit son JPEG, la vidéo d'une photo animée sa photo."""
    rels = list(rels)
    by_dir: dict[str, list[str]] = {}
    for r in rels:
        by_dir.setdefault(r.rpartition("/")[0], []).append(r)
    videos = {r for names in by_dir.values() for r in alone(names)}
    return [r for r in rels if r in videos or os.path.splitext(r)[1].lower() in IMAGE_EXTS - RAW_EXTS]


@dataclass
class Changes:
    """Fichiers qui changent entre la dernière publication et maintenant, chemins d'aujourd'hui."""

    renames: list[tuple[str, str]]  # dossiers
    old: dict[str, list[int]]  # publiés, à leur chemin d'aujourd'hui
    added: list[str]
    modified: list[str]
    deleted: list[str]
    moved: list[tuple[str, str]]


def changes(published: dict | None, now: dict) -> Changes:
    before = published or {"files": {}, "folders": {}}
    renames = _renames(before["folders"], now["folders"])
    old = {_rebase(rel, renames): sig for rel, sig in before["files"].items()}
    cur = now["files"]
    added = sorted(r for r in cur if r not in old)
    deleted = sorted(r for r in old if r not in cur)
    modified = sorted(r for r in cur if r in old and list(old[r]) != list(cur[r]))
    # renommée ou déplacée par GalWin (lien dur : même taille, même date) : ni ajoutée ni supprimée
    gone: dict[tuple, list[str]] = {}
    for rel in deleted:
        gone.setdefault(tuple(old[rel]), []).append(rel)
    moved = []
    for rel in added:
        if same := gone.get(tuple(cur[rel])):
            moved.append((same.pop(0), rel))
    added = [r for r in added if r not in {n for _, n in moved}]
    deleted = [r for r in deleted if r not in {o for o, _ in moved}]
    return Changes(renames, old, added, modified, deleted, moved)


def compare(published: dict | None, now: dict) -> dict:
    """L'aperçu : ce qui change entre la dernière publication et maintenant."""
    before = published or {"files": {}, "folders": {}}
    c = changes(published, now)
    renames, added, modified, deleted, moved, cur = c.renames, c.added, c.modified, c.deleted, c.moved, now["files"]
    shown = [
        {"from": o, "to": n}
        for o, n in sorted(renames)
        # un sous-dossier qui n'a fait que suivre son parent n'est pas montré
        if not any(o.startswith(po + "/") and n == pn + o[len(po) :] for po, pn in renames if (po, pn) != (o, n))
    ]

    out = {
        "first": not before["files"],  # rien de ce PC sur ce serveur : tout partira
        "published_at": (published or {}).get("published_at"),
        "renamed": shown,
        "files": len(added) + len(deleted) + len(modified) + len(moved),
        "moved": len(photos([n for _, n in moved])),
        "unreadable": now.get("unreadable", [])[:EXAMPLES],
        "kept": before.get("kept", 0),  # sur le serveur sans venir de ce PC : laissés en place
    }
    for key, rels in (("added", added), ("modified", modified), ("deleted", deleted)):
        out[key] = len(photos(rels))
        out[f"{key}_examples"] = photos(rels)[:EXAMPLES]
    out["pending"] = bool(out["files"] or shown)
    known = {now["folders"][fid] for fid in before["folders"] if fid in now["folders"]}
    new = _parents(photos(list(cur))) - known
    # le fichier d'identité d'un dossier (favoris) n'est pas une photo : il ne change rien à un partage
    moves = [rel for pair in moved for rel in pair]
    touched = [
        r for r in (*added, *deleted, *modified, *moves) if is_video(r) or os.path.splitext(r)[1].lower() in IMAGE_EXTS
    ]
    changed = _parents(touched) | _parents(n for _, n in renames) | {n for _, n in renames}
    out["folders"] = {"new": sorted(new), "changed": sorted(changed - new)}
    return out


def listing(published: dict | None, now: dict, trash: Trash) -> dict:
    """Les photos de l'aperçu : `uid` (miniature de la bibliothèque) et `rel`, plus `from` pour une photo déplacée. Une
    photo supprimée porte la `trash` (opération) où est sa miniature, si elle est encore dans la corbeille."""
    c = changes(published, now)

    def item(rel: str) -> dict:
        return {"uid": photo_id(PurePosixPath(rel)), "rel": rel}

    deleted = photos(c.deleted)
    by_file, by_path = trash.locate() if deleted else ({}, {})
    return {
        "added": [item(r) for r in photos(c.added)[:LISTED]],
        "modified": [item(r) for r in photos(c.modified)[:LISTED]],
        "moved": [{**item(n), "from": o} for o, n in c.moved if photos([n])][:LISTED],
        "deleted": [
            {**item(r), "trash": None, **(by_file.get(tuple(c.old[r])) or by_path.get(r) or {})}
            for r in deleted[:LISTED]
        ],
    }


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    fsutil.replace(tmp, path)


def create_router(db: Database, library: Path, state: Path, trash: Trash) -> APIRouter:
    router = APIRouter()
    lock = threading.Lock()

    def last(now: dict) -> dict | None:
        """La dernière publication, refaite d'abord si le PC vient d'être relié."""
        with lock:
            path = state / RELINKED
            if path.is_file():
                relinked = _load(path)
                _write(state / PUBLISHED, rebase(relinked or {"files": {}, "folders": {}}, now))
                (state / PUBLISHING).unlink(missing_ok=True)
                fsutil.unlink(path, missing_ok=True)
            return _load(state / PUBLISHED)

    def states() -> tuple[dict | None, dict]:
        """La dernière publication, et la bibliothèque maintenant."""
        now = snapshot(library)
        published = last(now)
        return published, settle(published, now)

    def preview() -> dict:
        return compare(*states())

    @router.get("/api/library/publish")
    def publish_preview():
        """Ce que la prochaine publication enverra au serveur."""
        return preview()

    @router.get("/api/library/publish/photos")
    def publish_photos():
        """Les photos que la prochaine publication enverra, déplacera ou retirera."""
        return listing(*states(), trash)

    @router.post("/api/library/publish/prepare")
    def publish_prepare():
        """Identité de chaque dossier écrite, état de la bibliothèque noté : Syncthing peut partir."""
        with writer.write_lock(library), db.session() as s:
            folder_meta.sync_all(s, library)
        published, snap = states()
        _write(state / PUBLISHING, snap)
        return {**compare(published, snap), "aside": to_put_aside(published, snap)}

    @router.post("/api/library/publish/done")
    def publish_done():
        """Syncthing a tout envoyé : l'état noté à la préparation devient la dernière publication."""
        snap = _load(state / PUBLISHING)
        if snap is not None:
            snap["published_at"] = datetime.now(UTC).isoformat(timespec="seconds")
            _write(state / PUBLISHED, snap)
            (state / PUBLISHING).unlink(missing_ok=True)
        return preview()

    return router
