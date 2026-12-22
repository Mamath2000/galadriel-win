"""Moteur factice du prototype J0 de GalWin (homelab#505) : imite le strict minimum de l'API de consultation de Galadriel
pour mesurer la fluidité du front sur une grosse bibliothèque, sans serveur ni vraies photos.

- `/api/auth/status` : un propriétaire déjà connecté ;
- `/api/library/photos` : `COUNT` photos, pagination par curseur comme le serveur ;
- miniatures : `VARIANTS` WebP de 320 px (générées au premier lancement), réparties sur toutes les photos ;
- le front construit (`--static`) est servi à la racine, comme le fera le moteur local de GalWin ;
- `/__bench/stats` : combien de photos le front a demandées (pour savoir quand le chargement est fini).

    python3 fake_engine.py --static ../../frontend/dist --port 8765 --count 50000
"""

from __future__ import annotations

import argparse
import random
from datetime import datetime, timedelta
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageDraw

VARIANTS = 300
HERE = Path(__file__).parent
THUMBS = HERE / ".thumbs"
BASE = datetime(2026, 12, 1, 12, 0, 0)

stats = {"served_max": 0, "thumbs": 0}
PAGE = {"size": 0}  # > 0 : pages plus grandes que demandé, pour accélérer le chargement pendant les mesures


def make_thumbs() -> None:
    THUMBS.mkdir(exist_ok=True)
    rnd = random.Random(7)
    for k in range(VARIANTS):
        out = THUMBS / f"{k}.webp"
        if out.exists():
            continue
        img = Image.new("RGB", (320, 240))
        d = ImageDraw.Draw(img)
        c1 = tuple(rnd.randrange(40, 220) for _ in range(3))
        c2 = tuple(rnd.randrange(40, 220) for _ in range(3))
        for y in range(240):  # dégradé + formes : un poids réaliste (~10 Ko), pas une image unie
            t = y / 239
            d.line([(0, y), (320, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(c1, c2)))
        for _ in range(40):
            x, y, r = rnd.randrange(320), rnd.randrange(240), rnd.randrange(6, 40)
            d.ellipse([x - r, y - r, x + r, y + r], fill=tuple(rnd.randrange(256) for _ in range(3)))
        img.save(out, "WEBP", quality=72)


def build(count: int, static: Path | None) -> FastAPI:
    app = FastAPI()

    def item(i: int) -> dict:
        return {
            "uid": f"{i:016x}",
            "name": f"IMG_{i:06d}.jpg",
            "taken_at": (BASE - timedelta(hours=i * 3)).isoformat(),
            "precision": "day",
            "width": 4032,
            "height": 3024,
            "folder_id": 1 + i % 40,
            "folder": f"Dossier {1 + i % 40}",
            "place": None,
        }

    @app.get("/api/auth/status")
    def auth_status():
        user = {
            "id": 1,
            "username": "bench",
            "email": None,
            "name": "Bench",
            "profile": "owner",
            "must_change_password": False,
            "created_at": "2026-01-01T00:00:00",
            "last_login_at": None,
        }
        return {
            "authenticated": True,
            "user": user,
            "instance": "bench",
            "no_accounts": False,
            "cookie_secure": False,
            "mail": False,
        }

    @app.get("/api/library/summary")
    def summary():
        return {"total": count, "no_date": 0, "favorites": 0, "first_year": 2000, "last_year": 2026, "albums": []}

    @app.get("/api/library/tags")
    def tags():
        return [{"id": 1, "name": "Bench", "category": "theme", "count": count}]

    @app.get("/api/library/photos")
    def photos(limit: int = 120, cursor: str | None = None):
        start = int(cursor) if cursor else 0
        end = min(count, start + (PAGE["size"] or min(limit, 500)))
        stats["served_max"] = max(stats["served_max"], end)
        return {"items": [item(i) for i in range(start, end)], "next": str(end) if end < count else None}

    @app.get("/api/library/photos/{uid}/thumb/{size}")
    def thumb(uid: str, size: int):
        try:
            i = int(uid, 16)
        except ValueError:
            raise HTTPException(404) from None
        stats["thumbs"] += 1
        return FileResponse(
            THUMBS / f"{(i * 7919) % VARIANTS}.webp",
            media_type="image/webp",
            headers={"Cache-Control": "max-age=86400"},
        )

    @app.get("/__bench/stats")
    def get_stats():
        return stats

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def other(rest: str):
        return JSONResponse([])

    if static:
        app.mount("/", StaticFiles(directory=static, html=True), name="static")
    return app


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--static", type=Path)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--count", type=int, default=50000)
    ap.add_argument("--page", type=int, default=0, help="taille de page imposée (mesures)")
    a = ap.parse_args()
    make_thumbs()
    PAGE["size"] = a.page
    uvicorn.run(build(a.count, a.static), host="127.0.0.1", port=a.port, log_level="warning")
