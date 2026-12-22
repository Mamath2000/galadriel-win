"""Lieux GeoNames : `python -m app.geo import [--countries FR] [--cities cities500] [--refresh]`, `search <nom>`."""

from __future__ import annotations

import argparse
import json
import logging
import sys

from ..config import Settings
from ..db import Database
from . import geonames, search


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.geo")
    sub = p.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("import", help="télécharge (au besoin) et importe les lieux GeoNames dans la base commune")
    i.add_argument("--countries", default="FR", help="pays complets (lieux habités), séparés par des virgules")
    i.add_argument("--cities", default="cities500", help="villes du monde : cities500, cities1000… ; vide : aucune")
    i.add_argument("--refresh", action="store_true", help="retélécharge les fichiers même s'ils sont en cache")
    f = sub.add_parser("search", help="cherche un lieu (vérification de l'import)")
    f.add_argument("q")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    settings = Settings.from_env()
    db = Database(settings.geo_url, "geo")
    try:
        db.upgrade()
        if args.cmd == "import":
            countries = [c.strip() for c in args.countries.split(",") if c.strip()]
            stats = geonames.load(db, settings.geonames, countries, args.cities or None, args.refresh)
            print(json.dumps(stats.as_dict(), ensure_ascii=False))
        else:
            for place in search.search(db, args.q):
                print(f"{place.label}  ({place.lat:.4f}, {place.lon:.4f})")
    finally:
        db.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
