"""Ce que l'écran Historique montre d'une opération : ses photos, ses dossiers, les valeurs avant et après.

Tout est déduit du journal (`LibraryOp.data`), rien n'est lu dans les fichiers. Une photo y est notée par son chemin du
moment : pour retrouver sa miniature, on suit les opérations faites depuis (`_Trail`), jusqu'à la bibliothèque ou à la
corbeille. Une photo renommée hors de Galadriel n'est pas retrouvée : elle n'a pas de miniature.
"""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.models import LibraryOp, OpStatus, Photo
from ..video import is_video
from . import dates
from .trash import DELETES, MISSING

SHOWN = 24  # miniatures par opération : une rangée sur un écran large
NAMES = 30  # tags et dossiers décrits par opération

Place = str | dict | None  # chemin dans la bibliothèque, `{trash, uid}` dans la corbeille, None : plus nulle part


def _parent(rel: str) -> str:
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


class _Trail:
    """Où est aujourd'hui une photo notée à un chemin d'autrefois. Se remonte de l'opération la plus récente à la plus
    ancienne : `now()` vaut pour un chemin tel qu'il était juste après l'opération qu'on s'apprête à remonter."""

    def __init__(self) -> None:
        self.places: dict[str, Place] = {}

    def now(self, rel: str) -> Place:
        return self.places.get(rel, rel)

    def back(self, op: LibraryOp, data: dict) -> None:
        if op.status not in (OpStatus.DONE, OpStatus.UNDONE):
            return  # en échec : les fichiers sont revenus en place
        moved: dict[str, Place] = {}
        for row in data.get("photos", []):
            if isinstance(row, list):  # une modification n'y met que des chemins : rien n'a bougé
                old, new = (row[1], row[0]) if op.kind == "undo" else (row[0], row[1])
                moved[old] = self.now(new)
        if op.status is OpStatus.DONE and op.kind in (*DELETES, MISSING):
            for p in _binned(op, data):
                moved[p["rel"]] = None if op.purged else {"trash": op.id, "uid": p["uid"]}
        self.places.update(moved)


def _binned(op: LibraryOp, data: dict) -> list[dict]:
    if op.kind == MISSING:
        return (data.get("missing") or {}).get("photos", [])
    gone = data.get("deleted") or {}
    return [{"uid": u, "rel": r} for u, r in zip(gone.get("uids", []), gone.get("photos", []), strict=False)]


def _rels(op: LibraryOp, data: dict) -> list[str]:
    """Chemins des photos de l'opération, tels qu'elle les a laissés (d'avant, pour une suppression)."""
    if binned := _binned(op, data):
        return [p["rel"] for p in binned]
    rows = data.get("photos", [])
    return sorted(r if isinstance(r, str) else r[0] if op.kind == "undo" else r[1] for r in rows)


def _folders(op: LibraryOp, data: dict, rels: list[str]) -> tuple[list[str], str | None]:
    """Dossiers de départ et d'arrivée ; sans arrivée, l'opération a eu lieu dans ces dossiers."""
    target = data.get("target")
    match op.kind:
        case "create_folder":
            return [], target
        case "rename_folder" | "move_folder":
            return [old for old, new in data.get("folders", []) if new == target], target
        case "merge_folders":
            return data.get("removed", []), target
        case "move_photos":
            return sorted({_parent(row[0]) for row in data.get("photos", [])}), target
        case "delete_folder":
            return (data.get("deleted") or {}).get("folders", [])[:1], None
        case "reorder":
            return [target or ""], None
        case _:
            return sorted({_parent(r) for r in rels}), None


# --- valeurs avant et après une modification ---


def _first(values: dict, *names: str) -> str | None:
    """Première valeur non vide parmi ces champs, quel que soit leur groupe exiftool s'il n'est pas donné."""
    for name in names:
        for key, value in values.items():
            if (key == name or (":" not in name and key.rsplit(":", 1)[-1] == name)) and value not in (None, ""):
                return str(value)
    return None


def _date(values: dict) -> dict | None:
    found = dates.parse_xmp(_first(values, "XMP-photoshop:DateCreated", "DateTimeOriginal", "CreateDate"))
    return {"taken_at": found[0].isoformat(), "precision": found[1].value} if found else None


def _gps(values: dict) -> str | None:
    out = []
    for name, negative in (("GPSLatitude", "S"), ("GPSLongitude", "W")):
        signed = _first(values, f"Composite:{name}")
        raw = signed or _first(values, name)
        try:
            value = float(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        if signed is None and (_first(values, f"{name}Ref") or "").upper().startswith(negative):
            value = -abs(value)
        out.append(f"{value:.5f}")
    return ", ".join(out)


def _tags(values: dict) -> set[str]:
    found = values.get("XMP-dc:Subject") or []
    return {str(t) for t in (found if isinstance(found, list) else [found])}


FIELDS = (
    ("date", "XMP-photoshop:DateCreated", _date),
    ("place", "XMP-iptcCore:Location", lambda v: _first(v, "XMP-iptcCore:Location", "City", "Country")),
    ("description", "XMP-dc:Description", lambda v: _first(v, "XMP-dc:Description", "ImageDescription")),
    ("gps", None, _gps),
    ("orientation", "EXIF:Orientation", lambda v: _first(v, "Orientation") or "1"),
)


def _changes(files: dict) -> tuple[list[dict], list[str], list[str]]:
    """Champs modifiés (`before` / `after` : la valeur commune, et combien de valeurs différentes), tags ajoutés,
    tags retirés. Un XMP annexe créé par la modification n'a pas de valeurs notées au journal."""
    snaps = [f for f in files.values() if not f.get("created")]
    changes = []
    for field, tag, read in FIELDS:
        pairs = []
        for snap in snaps:
            names = snap.get("tags", [])
            if tag in names if tag else any("GPS" in n for n in names):
                pairs.append((read(snap.get("values") or {}), read(snap.get("after") or {})))
        if all(before == after for before, after in pairs):
            continue
        change: dict = {"field": field}
        for side, values in zip(("before", "after"), zip(*pairs, strict=True), strict=True):
            distinct = {json.dumps(v, sort_keys=True): v for v in values}
            change[side] = next(iter(distinct.values())) if len(distinct) == 1 else None
            change[f"{side}_count"] = len(distinct)
        changes.append(change)
    added: set[str] = set()
    removed: set[str] = set()
    for snap in snaps:
        before, after = _tags(snap.get("values") or {}), _tags(snap.get("after") or {})
        added |= after - before
        removed |= before - after
    return changes, sorted(added), sorted(removed)


# --- description ---


def details(s: Session, ops: list[LibraryOp]) -> dict[int, dict]:
    """Description de chaque opération de `ops`, par numéro."""
    if not ops:
        return {}
    wanted = {op.id for op in ops}
    # Les modifications ne déplacent rien : seules celles qu'on décrit sont lues.
    q = select(LibraryOp).where(LibraryOp.id >= min(wanted)).order_by(LibraryOp.id.desc())
    trail, out, live = _Trail(), {}, set()
    for op in s.scalars(q.where((LibraryOp.kind != "edit") | LibraryOp.id.in_(wanted))):
        data = json.loads(op.data or "{}")
        if op.id in wanted:
            rels = _rels(op, data)
            binned = op.status is OpStatus.DONE and op.kind in (*DELETES, MISSING)
            if binned:
                places: list[Place] = [
                    None if op.purged else {"trash": op.id, "uid": p["uid"]} for p in _binned(op, data)[:SHOWN]
                ]
            elif op.status is OpStatus.FAILED and op.kind != "edit":
                places = []  # rien n'a changé
            else:
                places = [trail.now(r) for r in rels[:SHOWN]]
            live |= {p for p in places if isinstance(p, str)}
            sources, target = _folders(op, data, rels)
            changes, added, removed = _changes(data.get("edit") or {})
            out[op.id] = {
                "thumbs": places,
                "from": sources[:NAMES],
                "from_count": len(sources),
                "to": target,
                "changes": changes,
                "added": added[:NAMES],
                "removed": removed[:NAMES],
            }
        trail.back(op, data)
    uids: dict[str, str] = {}
    names = sorted(live)
    for i in range(0, len(names), 500):
        found = s.execute(select(Photo.rel_path, Photo.uid).where(Photo.rel_path.in_(names[i : i + 500])))
        uids.update({rel: uid for rel, uid in found})
    for card in out.values():
        card["thumbs"] = [
            {"uid": uids[p], "rel": p, "video": is_video(p)} if isinstance(p, str) and p in uids
            else p if isinstance(p, dict)
            else {"uid": None}
            for p in card["thumbs"]
        ]  # fmt: skip
    return out
