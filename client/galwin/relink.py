"""Délier puis relier le PC sans perdre de photo ni en faire revenir (homelab#518).

Un dossier retiré de Syncthing puis redéclaré perd l'historique des suppressions (essayé avec deux vrais Syncthing) :
une photo supprimée ou exportée pendant la coupure reviendrait dans l'atelier, un fichier modifié ferait une copie de
conflit. La mémoire est donc tenue ici :

- **au moment de délier** (`remember`), `unlinked.json` note, pour ce serveur, les fichiers de l'atelier que le PC
  connaît (ceux qu'il a, et les suppressions et modifications que le serveur n'a pas encore reçues) et ce qui lui a été
  publié ;
- **au moment de relier** (`resume`), avant que Syncthing reprenne, le serveur donne la liste de ses fichiers. Ceux que
  le PC connaissait et n'a plus, ou qu'il a changés, vont dans la corbeille du serveur (30 jours). Un fichier que le PC
  n'a jamais eu (photo d'un téléphone reçue pendant la coupure) reste et arrive dans l'atelier. La bibliothèque, elle,
  n'est que comparée : le moteur local en tire l'aperçu de la prochaine publication (`state/relinked.json`).

Dans le doute, rien n'est rangé : un serveur jamais vu, ou un autre, garde tout ce qu'il a. Si l'atelier du PC est
introuvable, la liaison est refusée : le serveur ne doit pas croire que tout a été supprimé.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import station as station_mod
from common import IS_WIN
from config import INSTANCE, Config

NOTES = "unlinked.json"
RELINKED = "relinked.json"  # lu par le moteur local (`app/library/publish.py`)
TOLERANCE_NS = 2_000_000_000
SKIP_DIRS = {".stversions", ".stfolder"}
SKIP_NAMES = {"Thumbs.db", "desktop.ini", ".DS_Store", ".stignore", ".stfolder"}
PLAN = "plan.json"


def state_path(home: Path) -> Path:
    """`state/` de l'instance locale ; même règle que `InstancePaths`."""
    return home / "data" / "instances" / INSTANCE / "state"


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def atelier_files(folder: Path) -> dict[str, list[int]]:
    """Fichiers de l'atelier du PC échangés avec le serveur (`{chemin relatif: [taille, mtime_ns]}`) ; mêmes règles que
    `server/app/sync/realign.py`."""
    out: dict[str, list[int]] = {}
    for root, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in names:
            if name in SKIP_NAMES or (name.startswith((".", "~syncthing~")) and name.endswith(".tmp")):
                continue
            path = Path(root) / name
            try:
                st = path.stat()
            except OSError:
                continue
            out[path.relative_to(folder).as_posix()] = [st.st_size, st.st_mtime_ns]
    return out


def from_pc(rel: str) -> bool:
    """Fichier que seul GalWin écrit (plan, JSON des photos, sauvegarde des personnes), jamais une photo."""
    return rel.endswith(".json") or rel.startswith(".personnes/")


# --- mémoire des serveurs quittés ------------------------------------------------------------------------------------


def _notes(home: Path) -> list[dict]:
    servers = read_json(home / NOTES).get("servers")
    return [n for n in servers if isinstance(n, dict)] if isinstance(servers, list) else []


def find(home: Path, p: station_mod.Pairing) -> dict | None:
    """Ce que le PC avait noté en quittant ce serveur ; None s'il ne le connaît pas."""
    for note in _notes(home):
        if note.get("server_id") and p.server_id:
            if note["server_id"] == p.server_id:
                return note
        elif note.get("server_device_id") == p.server_device_id and note.get("folder_id") == p.folder_id:
            return note
    return None


def _note(home: Path, p: station_mod.Pairing, atelier: dict, library: dict, published_at: str | None) -> None:
    """Remplace la note de ce serveur ; celles des autres restent."""
    old = find(home, p)
    fresh = {
        "server_id": p.server_id,
        "server_device_id": p.server_device_id,
        "folder_id": p.folder_id,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "atelier": atelier,
        "library": library,
        "published_at": published_at,
    }
    write_json(home / NOTES, {"servers": [n for n in _notes(home) if n != old] + [fresh]})


# --- délier ----------------------------------------------------------------------------------------------------------


def unsent(st, p: station_mod.Pairing) -> list[str]:
    """Fichiers de l'atelier dont le serveur n'a pas encore la dernière version, suppressions comprises, d'après ce que
    Syncthing sait de lui (marche aussi s'il est hors ligne)."""
    if not any(f["id"] == p.folder_id for f in st.folders()):
        return []
    # le chemin d'un fichier porte des `\\` dans l'API de Syncthing sous Windows
    return [n.replace("\\", "/") if IS_WIN else n for n in st.remote_need(p.folder_id, p.server_device_id)]


def remember(home: Path, cfg: Config, p: station_mod.Pairing, before: dict, pending: list[str]) -> None:
    """Note ce que le PC connaît de ce serveur. `before` : l'atelier relevé avant la pause de Syncthing (une photo
    exportée entre-temps reste connue) ; `pending` : `unsent()`, notés sans taille : le serveur a une autre version."""
    # ce que le PC avait en reliant : si le serveur n'a jamais répondu depuis, Syncthing ignore ce qui a été supprimé
    linked = (find(home, p) or {}).get("atelier") or {}
    atelier: dict[str, int | None] = {rel: size for rel, size in linked.items() if size is not None}
    atelier.update({rel: sig[0] for rel, sig in before.items()})
    atelier.update({rel: sig[0] for rel, sig in atelier_files(station_mod.atelier_path(home, cfg)).items()})
    atelier.update(dict.fromkeys(pending))
    published = read_json(state_path(home) / "published.json")
    if waiting := read_json(state_path(home) / RELINKED):  # relié, puis délié sans que l'aperçu ait été ouvert
        published = {"files": waiting.get("known") or {}, "published_at": waiting.get("published_at")}
    _note(home, p, atelier, published.get("files") or {}, published.get("published_at"))


# --- relier ----------------------------------------------------------------------------------------------------------


def to_put_aside(known: dict[str, int | None], server: dict, mine: dict) -> dict[str, list[int]]:
    """Les fichiers de l'atelier du serveur à ranger dans sa corbeille : ceux que le PC connaissait et n'a plus, ou dont
    il a une autre version. Le reste est laissé : inconnu du PC, ou identique."""
    out = {}
    for rel, sig in server.items():
        here = mine.get(rel)
        if here is not None and here[0] == sig[0] and abs(here[1] - sig[1]) <= TOLERANCE_NS:
            continue
        was_known = rel in known and (known[rel] is None or known[rel] == sig[0] or from_pc(rel))
        if was_known or (here is not None and from_pc(rel)):
            out[rel] = sig
    return out


def resume(home: Path, cfg: Config, api: station_mod.StationApi, p: station_mod.Pairing) -> None:
    """Avant de redéclarer les dossiers dans Syncthing, et avant que le PC se considère relié. Lève `Refused` ou
    `Unreachable` : rien n'est alors relié, tout est à refaire sans dommage."""
    note = find(home, p)
    atelier = station_mod.atelier_path(home, cfg)
    mine = atelier_files(atelier)
    sizes = {rel: sig[0] for rel, sig in mine.items()}
    if not p.server_id:  # serveur d'avant homelab#518 : il ne sait ni lister ses fichiers, ni les ranger
        if note is not None:
            raise station_mod.Refused(409, "server_too_old")
        write_json(state_path(home) / RELINKED, {"files": {}, "folders": {}, "known": {}})
        _note(home, p, sizes, {}, None)
        return
    if note is not None and (
        not atelier.is_dir()
        or not station_mod.library_path(home, cfg).is_dir()
        or (PLAN in note["atelier"] and PLAN not in mine)
    ):
        raise station_mod.Refused(409, "atelier_missing")
    server = api.get("/api/sync/station/files", timeout=600)
    library = server["library"]
    known, published_at = (note["library"], note["published_at"]) if note is not None else ({}, None)
    write_json(
        state_path(home) / RELINKED,
        {"files": library["files"], "folders": library["folders"], "known": known, "published_at": published_at},
    )
    if note is not None and (aside := to_put_aside(note["atelier"], server["atelier"], mine)):
        status, body = api.post("/api/sync/station/aside", {"atelier": aside})
        if status != 200:
            raise station_mod.Refused(status, str(body.get("detail", "")))
        if body.get("changed"):
            raise station_mod.Refused(409, "files_changed")
    _note(home, p, sizes, known, published_at)


def clean(st) -> None:
    """Retire du Syncthing du PC ce qui resterait d'une liaison précédente (GalWin fermé au milieu)."""
    for folder in st.folders():
        if folder["id"].startswith("galadriel.") and folder["id"].endswith((".atelier", ".library")):
            st.remove_folder(folder["id"])
    for device in st.devices():
        if device.get("name") == station_mod.SERVER_NAME:
            st.remove_device(device["deviceID"])
