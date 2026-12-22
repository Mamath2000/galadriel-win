"""Temps de réponse de l'API de l'atelier sur un atelier fictif (homelab#479).

Usage : `make bench-atelier [ATELIER_PHOTOS=4000]` (depuis server/, avec le venv). Dossier jetable, lots de 500 photos
(fichiers vides : aucune image n'est décodée, on mesure l'index et l'API), une photo sur deux vérifiée et rangée dans un
groupe de 25. Avec `--atelier <chemin>`, copie un vrai atelier au lieu d'en générer un.
"""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.atelier.files import photo_id
from app.atelier.inbox import lot_id
from app.auth.api import COOKIE
from app.config import Settings
from app.console.hosting import Hosting
from app.db.core import User
from app.main import create_app
from app.registry import open_core

PER_LOT = 500
PER_GROUP = 25


def populate(atelier: Path, n: int) -> None:
    groups: list[dict] = []
    lots: dict[str, list[str]] = {}
    for k in range((n + PER_LOT - 1) // PER_LOT):
        name = f"2026-{k % 12 + 1:02d} - téléphone {k // 12 + 1}"
        d = atelier / name
        d.mkdir(parents=True)
        stems = [f"IMG_{k:03d}{i:05d}" for i in range(min(PER_LOT, n - k * PER_LOT))]
        for i, stem in enumerate(stems):
            (d / f"{stem}.jpg").write_bytes(b"")
            if i % 2 == 0:
                (d / f"{stem}.json").write_text(json.dumps({"version": 1, "state": "checked"}))
        lots[name] = stems
        checked = [f"{name}/{s}" for s in stems[::2]]
        for i in range(0, len(checked), PER_GROUP):
            date = {"year": 2026, "month": k % 12 + 1}
            groups.append(
                {
                    "id": f"grp{len(groups):05d}",
                    "date": date,
                    "label": f"Sortie {len(groups)}",
                    "photos": checked[i : i + PER_GROUP],
                }
            )
    (atelier / "plan.json").write_text(json.dumps({"version": 1, "groups": groups, "lots": lots}))


def timed(client: TestClient, method: str, url: str, runs: int, **kw) -> tuple[float, int]:
    getattr(client, method)(url, **kw)  # chauffe : premier parcours de l'atelier
    times = []
    for _ in range(runs):
        t = time.perf_counter()
        r = getattr(client, method)(url, **kw)
        times.append((time.perf_counter() - t) * 1000)
        assert r.status_code < 300, (url, r.status_code, r.text[:200])
    return statistics.median(times), len(r.content)


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--photos", type=int, default=4000)
    p.add_argument("--runs", type=int, default=7)
    p.add_argument("--atelier", type=Path, help="copier cet atelier au lieu d'en générer un")
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        settings = Settings(data=Path(tmp))
        core = open_core(settings)
        _, owner, _ = Hosting(core, settings).create_instance("bench", None, owner="bench")
        with core.session() as s:
            s.get(User, owner.id).must_change_password = False
        app = create_app(settings)
        atelier = app.state.hub.get("bench").instance.atelier
        client = TestClient(app)
        client.cookies.set(COOKIE, app.state.auth.open_session(owner, "bench", None))
        t = time.perf_counter()
        if args.atelier:
            shutil.rmtree(atelier.root, ignore_errors=True)
            shutil.copytree(args.atelier, atelier.root)
        else:
            populate(atelier.root, args.photos)
        print(f"génération : {time.perf_counter() - t:.1f} s", file=sys.stderr)

        lots = atelier.lots()
        name = lots[-1]
        photos = atelier.photos(name)
        last = photo_id(photos[-1].key)
        group = next((g.id for g in atelier.read_plan().groups), None)
        total = sum(len(atelier.photos(lot)) for lot in lots)
        rows = [
            ("Lots (écran Lots)", "get", "/api/atelier/lots", {}),
            (
                f"Un lot ({len(photos)} photos, Trier)",
                "get",
                f"/api/atelier/lots/{lot_id(name)}",
                {},
            ),
            (
                "Photos vérifiées (Regrouper)",
                "get",
                "/api/atelier/photos?state=checked",
                {},
            ),
            ("Groupes (Regrouper, Exporter)", "get", "/api/atelier/plan", {}),
            ("Une photo", "get", f"/api/atelier/photos/{last}", {}),
            (
                "Un clic (PATCH d'une photo)",
                "patch",
                f"/api/atelier/photos/{last}",
                {"json": {"rotate": 90}},
            ),
            ("Tags de l'atelier", "get", "/api/atelier/tags", {}),
        ]
        if group:
            rows.append(("Un groupe", "get", f"/api/atelier/groups/{group}", {}))
        head = f"Requête ({total} photos, {len(lots)} lots, médiane de {args.runs})"
        print(f"\n| {head} | Temps | Réponse |\n|---|---:|---:|")
        for label, method, url, kw in rows:
            ms, size = timed(client, method, url, args.runs, **kw)
            print(f"| {label} | {ms:.0f} ms | {size / 1024:.0f} Ko |")
        core.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
