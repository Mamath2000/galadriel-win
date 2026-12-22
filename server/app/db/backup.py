"""Sauvegarde de ce qui n'existe que dans la base (albums, favoris) et reconstruction complète par rescan.

Les clés du JSON sont stables d'une base à l'autre : noms de tags et chemins relatifs, jamais les `id`.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from . import Database
from .models import Album, AlbumMatch, Favorite, Photo, Tag, TagCategory

FORMAT_VERSION = 1


def export_data(s: Session) -> dict[str, Any]:
    albums = s.scalars(select(Album).options(selectinload(Album.tags)).order_by(Album.name)).all()
    favorites = s.execute(
        select(Photo.rel_path, Favorite.created_at)
        .join(Favorite, Favorite.photo_id == Photo.id)
        .order_by(Photo.rel_path)
    ).all()
    return {
        "version": FORMAT_VERSION,
        "exported_at": datetime.now().replace(microsecond=0).isoformat(),
        "albums": [
            {
                "name": a.name,
                "match": a.match.value,
                "date_from": a.date_from.isoformat() if a.date_from else None,
                "date_to": a.date_to.isoformat() if a.date_to else None,
                "tags": sorted(({"category": t.category.value, "name": t.name} for t in a.tags), key=_tag_key),
            }
            for a in albums
        ],
        "favorites": [{"path": p, "created_at": c.isoformat() if c else None} for p, c in favorites],
    }


def _tag_key(t: dict) -> tuple[str, str]:
    return t["category"], t["name"]


def _tag(s: Session, category: str, name: str) -> Tag:
    cat = TagCategory(category)
    tag = s.scalar(select(Tag).where(Tag.category == cat, Tag.name == name))
    if tag is None:
        tag = Tag(category=cat, name=name)
        s.add(tag)
    return tag


def import_data(s: Session, data: dict[str, Any]) -> dict[str, int]:
    """Réimporte albums (remplacés par nom) et favoris (par chemin). Les photos absentes de l'index sont ignorées."""
    if data.get("version") != FORMAT_VERSION:
        raise ValueError(f"format de sauvegarde inconnu : {data.get('version')!r}")
    stats = {"albums": 0, "favorites": 0, "favorites_missing": 0}
    for a in data.get("albums", []):
        album = s.scalar(select(Album).where(Album.name == a["name"])) or Album(name=a["name"])
        album.match = AlbumMatch(a.get("match", "all"))
        album.date_from = date.fromisoformat(a["date_from"]) if a.get("date_from") else None
        album.date_to = date.fromisoformat(a["date_to"]) if a.get("date_to") else None
        album.tags = [_tag(s, t["category"], t["name"]) for t in a.get("tags", [])]
        s.add(album)
        stats["albums"] += 1
    s.flush()

    paths = [f["path"] for f in data.get("favorites", [])]
    ids = {r: i for r, i in s.execute(select(Photo.rel_path, Photo.id).where(Photo.rel_path.in_(paths)))}
    for f in data.get("favorites", []):
        pid = ids.get(f["path"])
        if pid is None:
            stats["favorites_missing"] += 1
            continue
        if s.get(Favorite, pid) is None:
            fav = Favorite(photo_id=pid)
            if f.get("created_at"):
                fav.created_at = datetime.fromisoformat(f["created_at"])
            s.add(fav)
        stats["favorites"] += 1
    return stats


def export_file(db: Database, path: Path) -> Path:
    with db.session() as s:
        data = export_data(s)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return path


def import_file(db: Database, path: Path) -> dict[str, int]:
    data = json.loads(path.read_text(encoding="utf-8"))
    with db.session() as s:
        return import_data(s, data)


def rebuild(db: Database, backup_dir: Path, scan: Callable[[Database], Any] | None) -> dict[str, Any]:
    """Sauvegarde albums et favoris, vide la base, la recrée, rescanne la bibliothèque, puis réimporte."""
    backup = export_file(db, backup_dir / f"backup-{datetime.now():%Y%m%d-%H%M%S}.json")
    db.reset()
    scanned = scan(db) if scan else None
    stats = import_file(db, backup)
    return {"backup": str(backup), "scan": scanned, **stats}
