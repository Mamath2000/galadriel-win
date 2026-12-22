"""Temps de réponse de l'API de consultation sur une bibliothèque fictive (index seul, sans fichiers).

Usage : `make bench [PHOTOS=50000]` (depuis server/, avec le venv). Base SQLite jetable dans un dossier temporaire.
Répartition proche d'une bibliothèque de photos anciennes : beaucoup de dates à l'année, quelques photos sans date.
"""

from __future__ import annotations

import argparse
import random
import statistics
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path, PurePosixPath

from fastapi.testclient import TestClient
from sqlalchemy import insert, select

from app.auth.api import COOKIE
from app.config import Settings
from app.console.hosting import Hosting
from app.db.core import User
from app.db.models import Album, AlbumMatch, AlbumTag, Favorite, Folder, Photo, PhotoTag, Tag, TagCategory
from app.library import search
from app.main import create_app
from app.registry import open_core
from app.service import photo_id

EVENTS = ["Noël", "Vacances", "Mariage", "Communion", "Anniversaire", "Bretagne", "Montagne", "Pâques", "Plage", "Fête"]
PEOPLE = [f"Personne {i}" for i in range(80)]
PLACES = ["Bretagne", "Pyrénées", "Paris", "Saint-Malo", "Corrèze", "Pays basque", "Suède", "Jura"]
THEMES = [f"Thème {i}" for i in range(100)] + ["Sapin", "Mer", "Neige"]


def populate(db, n: int, seed: int = 1) -> None:
    rnd = random.Random(seed)
    with db.session() as s:
        root = Folder(rel_path="", name="")
        s.add(root)
        s.flush()
        folders = []
        for year in range(1960, 2026):
            y = Folder(rel_path=str(year), name=str(year), parent_id=root.id)
            s.add(y)
            s.flush()
            for k in range(30):
                name = f"{year} - {rnd.choice(EVENTS)} {k}"
                f = Folder(rel_path=f"{year}/{name}", name=name, parent_id=y.id)
                s.add(f)
                folders.append((year, f))
        vrac = Folder(rel_path="vrac", name="vrac", parent_id=root.id)
        s.add(vrac)
        s.flush()
        tags = (
            [Tag(name=p, category=TagCategory.PERSON) for p in PEOPLE]
            + [Tag(name=p, category=TagCategory.PLACE) for p in PLACES]
            + [Tag(name=t, category=TagCategory.THEME) for t in THEMES]
        )
        s.add_all(tags)
        s.flush()
        folder_rows = [(y, f.id, f.rel_path) for y, f in folders]

    rows, links = [], []
    for i in range(n):
        if rnd.random() < 0.05:
            year, fid, rel_dir = None, vrac.id, "vrac"
        else:
            year, fid, rel_dir = rnd.choice(folder_rows)
        rel = f"{rel_dir}/IMG_{i:06d}.jpg"
        r = rnd.random()
        if year is None:
            when, prec, month = None, None, None
        elif r < 0.6:
            when, prec, month = datetime(year, 1, 1), "year", None
        elif r < 0.8:
            m = rnd.randint(1, 12)
            when, prec, month = datetime(year, m, 1), "month", m
        else:
            m = rnd.randint(1, 12)
            when, prec, month = datetime(year, m, rnd.randint(1, 28), rnd.randint(8, 22), rnd.randint(0, 59)), "time", m
        chosen = rnd.sample(tags, rnd.randint(0, 4))
        rows.append(
            {
                "uid": photo_id(PurePosixPath(rel)),
                "rel_path": rel,
                "folder_id": fid,
                "size": 1_400_000,
                "mtime_ns": 1,
                "width": 3600,
                "height": 2400,
                "taken_at": when,
                "year": year,
                "month": month,
                "date_precision": prec,
                "date_source": "exif" if when else "unknown",
                "description": None,
                "search_text": search.search_text(*PurePosixPath(rel).parent.parts, *(t.name for t in chosen)),
            }
        )
        links.append([t.id for t in chosen])

    with db.session() as s:
        s.execute(insert(Photo.__table__), rows)
        ids = dict(s.execute(select(Photo.rel_path, Photo.id)).all())
        pt = [{"photo_id": ids[r["rel_path"]], "tag_id": t} for r, ts in zip(rows, links, strict=True) for t in ts]
        s.execute(insert(PhotoTag.__table__), pt)
        s.execute(insert(Favorite.__table__), [{"photo_id": pid} for pid in rnd.sample(list(ids.values()), 400)])
        for k in range(10):
            a = Album(name=f"Album {k}", match=AlbumMatch.ANY if k % 2 else AlbumMatch.ALL)
            s.add(a)
            s.flush()
            s.execute(insert(AlbumTag.__table__), [{"album_id": a.id, "tag_id": t.id} for t in rnd.sample(tags, 2)])
    print(f"{n} photos, {len(folder_rows) + 67} dossiers, {len(tags)} tags, {len(pt)} liens photo-tag", file=sys.stderr)


def timed(client: TestClient, url: str, runs: int) -> tuple[float, int]:
    client.get(url)  # chauffe (cache de pages SQLite)
    times = []
    for _ in range(runs):
        t = time.perf_counter()
        r = client.get(url)
        times.append((time.perf_counter() - t) * 1000)
        assert r.status_code == 200, (url, r.status_code, r.text[:200])
    return statistics.median(times), len(r.content)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--photos", type=int, default=50_000)
    p.add_argument("--runs", type=int, default=7)
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        settings = Settings(data=root)
        core = open_core(settings)
        _, owner, _ = Hosting(core, settings).create_instance("bench", None, owner="bench")
        with core.session() as s:
            s.get(User, owner.id).must_change_password = False
        app = create_app(settings)
        db = app.state.hub.get("bench").instance.db
        client = TestClient(app)
        client.cookies.set(COOKIE, app.state.auth.open_session(owner, "bench", None))
        t = time.perf_counter()
        populate(db, args.photos)
        print(f"génération : {time.perf_counter() - t:.1f} s", file=sys.stderr)

        first = client.get("/api/library/photos?year=1977&limit=200").json()
        with db.session() as s:
            folder = s.scalar(select(Folder.id).where(Folder.rel_path == "1977"))
            tag = s.scalar(select(Tag.id).where(Tag.name == "Sapin"))
            uid = s.scalar(select(Photo.uid).where(Photo.year == 1977).limit(1))
        urls = [
            ("Résumé", "/api/library/summary"),
            ("Années (Explorer)", "/api/library/years"),
            ("Mois d'une année", "/api/library/years/1977"),
            ("Photos d'une année, 1re page (200)", "/api/library/photos?year=1977&limit=200"),
            ("Photos d'une année, page suivante", f"/api/library/photos?year=1977&limit=200&cursor={first['next']}"),
            ("Toutes les photos, 1re page", "/api/library/photos?limit=200"),
            ("Photos d'un dossier (sous-dossiers compris)", f"/api/library/photos?folder={folder}&limit=200"),
            ("Photos d'un tag", f"/api/library/photos?tag={tag}&limit=200"),
            ("Sans date", "/api/library/photos?undated=true&limit=200"),
            ("Dossiers (arbre complet)", "/api/library/folders"),
            ("Tags avec comptes", "/api/library/tags"),
            ("Recherche « noel »", "/api/library/search?q=noel"),
            ("Recherche « personne 12 1977 »", "/api/library/search?q=personne%2012%201977"),
            ("Recherche « années 80 bretagne »", "/api/library/search?q=ann%C3%A9es%2080%20bretagne"),
            ("Recherche sans résultat", "/api/library/search?q=introuvable"),
            ("Détail d'une photo", f"/api/library/photos/{uid}"),
        ]
        print(f"\n| Requête ({args.photos} photos, médiane de {args.runs}) | Temps | Réponse |\n|---|---:|---:|")
        for label, url in urls:
            ms, size = timed(client, url, args.runs)
            print(f"| {label} | {ms:.0f} ms | {size / 1024:.0f} Ko |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
