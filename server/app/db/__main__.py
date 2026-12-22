"""Commandes de la base : `python -m app.db <commande>` (voir `make help`, cibles db-*)."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from ..config import Settings
from ..registry import Registry, RegistryError, open_core, open_instance
from . import SCHEMAS, Database, backup, sqlite_url


def upgrade_all(settings: Settings) -> int:
    """Bases communes, puis celle de chaque instance du registre ; une instance en échec n'arrête pas les autres."""
    core = open_core(settings)
    ids = [record.id for record in Registry(core, settings.instances).list()]
    core.dispose()
    geo = Database(settings.geo_url, "geo")
    geo.upgrade()
    geo.dispose()
    failed = 0
    for instance_id in ids:
        try:
            open_instance(settings, instance_id).db.dispose()
            print(f"{instance_id} : à jour")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"{instance_id} : échec, {e}", file=sys.stderr)
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.db")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser(
        "upgrade", help="applique les migrations : bases communes et toutes les instances (fait aussi au démarrage)"
    )
    c = sub.add_parser("check", help="vérifie que les modèles et les migrations concordent (les trois schémas)")
    c.add_argument("--schema", choices=sorted(SCHEMAS), help="un seul schéma")
    r = sub.add_parser("revision", help="génère une migration à partir des modèles d'un schéma")
    r.add_argument("--schema", choices=sorted(SCHEMAS), required=True)
    r.add_argument("-m", "--message", required=True)
    one = argparse.ArgumentParser(add_help=False)
    one.add_argument("--instance", required=True, metavar="ID", help="instance visée (python -m app.console list)")
    sub.add_parser("reset", parents=[one], help="vide la base de l'instance et la recrée (développement)")
    e = sub.add_parser("export", parents=[one], help="exporte albums et favoris de l'instance en JSON")
    e.add_argument("file", nargs="?", type=Path)
    i = sub.add_parser("import", parents=[one], help="réimporte albums et favoris dans l'instance depuis un JSON")
    i.add_argument("file", type=Path)
    sub.add_parser("rebuild", parents=[one], help="sauvegarde, vide, recrée, rescanne et réimporte")
    args = p.parse_args(argv)

    settings = Settings.from_env()
    match args.cmd:
        case "check":
            # Modèles contre fichiers de migration, sur des bases jetables : les vraies bases ne sont pas touchées.
            with tempfile.TemporaryDirectory() as tmp:
                for schema in [args.schema] if args.schema else sorted(SCHEMAS):
                    scratch = Database(sqlite_url(Path(tmp) / f"{schema}.db"), schema)
                    scratch.upgrade()
                    scratch.check()
                    scratch.dispose()
            print("modèles et migrations concordent")
            return 0
        case "revision":
            # Sur une base jetable à jour : la migration générée ne contient que l'écart avec les modèles.
            with tempfile.TemporaryDirectory() as tmp:
                scratch = Database(sqlite_url(Path(tmp) / "revision.db"), args.schema)
                scratch.upgrade()
                scratch.revision(args.message)
                scratch.dispose()
            return 0
        case "upgrade":
            return upgrade_all(settings)

    try:
        inst = open_instance(settings, args.instance)
    except RegistryError as err:
        print(err, file=sys.stderr)
        return 2
    db, paths = inst.db, inst.paths
    backups = paths.backups
    try:
        match args.cmd:
            case "reset":
                db.reset()
            case "export":
                out = args.file or backups / f"backup-{datetime.now():%Y%m%d-%H%M%S}.json"
                print(backup.export_file(db, out))
            case "import":
                print(json.dumps(backup.import_file(db, args.file)))
            case "rebuild":
                from ..library import Scanner

                def scan(d: Database) -> dict:
                    return Scanner(d, paths.library, paths.thumbs).scan().as_dict()

                print(json.dumps(backup.rebuild(db, backups, scan=scan), ensure_ascii=False))
    finally:
        db.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
