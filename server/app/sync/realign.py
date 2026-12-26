"""Reprise d'un PC GalWin délié puis relié (homelab#518) : ce que le serveur a, et ce qu'il range à la demande du PC.

Un dossier retiré de Syncthing puis redéclaré perd l'historique des suppressions (essayé avec deux vrais Syncthing) :
ce que le PC a supprimé pendant la coupure reviendrait, ce qu'il a modifié ferait des copies de conflit. Le PC compare
donc lui-même, **avant** que Syncthing reprenne : il lit la liste des fichiers d'ici (`GET /api/sync/station/files`) et
désigne ceux qu'il connaissait et n'a plus, ou qu'il a changés (`POST /api/sync/station/aside`).

Le serveur ne supprime rien : un fichier désigné, s'il est toujours celui de la liste (taille et date), est déplacé dans
`.stversions/`, la corbeille de Syncthing (30 jours), comme si la suppression était arrivée par la synchro.
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime
from pathlib import Path

from .. import fsutil

SERVER_ID = "server-id"  # dans `state/`, donc sauvegardé et restauré avec l'instance
TRASH = ".stversions"
TOLERANCE_NS = 2_000_000_000  # date d'un même fichier d'un système de fichiers à l'autre
_SKIP_DIRS = {TRASH, ".stfolder"}
_SKIP_NAMES = {"Thumbs.db", "desktop.ini", ".DS_Store", ".stignore", ".stfolder"}

Signature = list[int]  # [taille, mtime_ns]


def server_id(state: Path) -> str:
    """Identité stable de cette instance sur ce serveur : le PC sait ainsi s'il retrouve le même, ou un serveur vide."""
    path = state / SERVER_ID
    try:
        if known := path.read_text(encoding="utf-8").strip():
            return known
    except OSError:
        pass
    state.mkdir(parents=True, exist_ok=True)
    fresh = uuid.uuid4().hex
    tmp = state / f".{SERVER_ID}.{fresh}.tmp"
    tmp.write_text(fresh, encoding="utf-8")
    try:
        os.link(tmp, path)  # deux demandes à la fois : la première arrivée fait foi
    except FileExistsError:
        pass
    except OSError:  # pas de lien dur sur ce disque
        fsutil.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return path.read_text(encoding="utf-8").strip() or fresh


def same_file(a: Signature, b: Signature) -> bool:
    return a[0] == b[0] and abs(a[1] - b[1]) <= TOLERANCE_NS


def atelier_files(atelier: Path) -> dict[str, Signature]:
    """Fichiers de l'atelier que Syncthing échange (`{chemin relatif: [taille, mtime_ns]}`), dossiers cachés du moteur
    compris (`.personnes/`) ; ni la corbeille, ni les temporaires."""
    out: dict[str, Signature] = {}
    for root, dirs, names in os.walk(atelier):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
        for name in names:
            if name in _SKIP_NAMES or (name.startswith((".", "~syncthing~")) and name.endswith(".tmp")):
                continue
            path = Path(root) / name
            try:
                st = path.lstat()
            except OSError:
                continue
            if not path.is_symlink():
                out[path.relative_to(atelier).as_posix()] = [st.st_size, st.st_mtime_ns]
    return out


def set_aside(root: Path, wanted: dict[str, Signature], present: dict[str, Signature]) -> tuple[int, list[str]]:
    """Range dans la corbeille de Syncthing les fichiers désignés. Rend leur nombre, et ceux laissés en place parce
    qu'ils ont changé depuis la liste. Un chemin n'est jamais pris dans la demande : il doit être dans `present`, ce que
    le serveur vient de lire lui-même ; un fichier déjà parti ne compte pas."""
    done, changed = 0, []
    for rel in sorted(wanted):
        if rel not in present:
            continue
        if not same_file(present[rel], wanted[rel]):
            changed.append(rel)
            continue
        source, target = root / rel, _free(root / TRASH / rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        fsutil.rename(source, target)
        os.utime(target)  # la corbeille de Syncthing compte ses 30 jours depuis cette date
        done += 1
        parent = source.parent
        while parent != root:
            try:
                parent.rmdir()  # seulement s'il est vide : un lot traité ne revient pas en dossier vide
            except OSError:
                break
            parent = parent.parent
    return done, changed


def _free(target: Path) -> Path:
    """Une version déjà gardée sous ce nom n'est jamais écrasée."""
    if not target.exists():
        return target
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for n in range(1000):
        other = target.with_name(f"{target.stem}~{stamp}{f'-{n}' if n else ''}{target.suffix}")
        if not other.exists():
            return other
    raise FileExistsError(target)
