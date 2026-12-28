"""Console en ligne de commande : `python -m app.console <commande>` (dans le conteneur : `docker compose exec …`).

- `serve` : la console web, en HTTPS sur le port 8010 (certificat créé au besoin, `tls.py`) ;
- `create-manager <identifiant>` : un gestionnaire, qui se connecte à la console web ;
- `reset-manager <identifiant>` : nouveau mot de passe temporaire d'un gestionnaire, sessions fermées ;
- `create-instance <id> --owner <compte>` : inscrit l'instance, crée son arborescence, sa base et son propriétaire ;
- `list` : les instances du registre et leurs comptes ;
- `reset-password <compte>` : nouveau mot de passe temporaire d'un compte d'instance (secours sans e-mail), sessions
  fermées ;
- `reset-2fa <compte>` : retire la double authentification d'un compte d'instance (téléphone et codes de secours
  perdus), sessions fermées ; son mot de passe ne change pas (homelab#419).

Sauvegarde PBS, pilotée par Homelab Manager (homelab#462, `app/backup.py`) :

- `instances --json` : les instances et ce qu'il faut envoyer de chacune, par racine (`instances/…`, `inbox/…`) ;
- `backup-prepare --instance <id>` : gèle les écritures de l'instance et écrit l'instantané de sa base ;
  `backup-prepare --core` : instantané de la base commune ;
- `backup-release --instance <id>` : dégèle, à appeler même si l'envoi a échoué ;
- `restore-check <dossier>` : vérifie une instance restaurée (sortie JSON, code 1 si un problème est trouvé).

Les mots de passe temporaires ne s'affichent qu'une fois, ici ; ils sont à remplacer à la première connexion.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from pathlib import Path

from sqlalchemy import func, select

from .. import backup
from ..auth.sessions import AuthError
from ..config import Settings
from ..db.core import User
from ..instance import InstancePaths
from ..registry import RegistryError, open_core
from . import tls
from .health import PORT
from .hosting import Hosting
from .managers import ManagerAuth


def _banner(title: str, lines: list[str]) -> None:
    bar = "=" * 64
    print("\n".join(["", bar, f"  Galadriel : {title}", *(f"  {x}" for x in lines), bar, ""]))


def serve(settings: Settings) -> int:
    import uvicorn

    from .app import create_app

    settings.check_writable(console=True)
    try:
        cert, key = tls.ensure(settings.console_secrets)
    except (tls.TlsError, OSError) as e:
        print(f"HTTPS de la console : {e}", file=sys.stderr)
        return 1
    config = uvicorn.Config(create_app(settings), host="0.0.0.0", port=PORT, ssl_certfile=cert, ssl_keyfile=key)
    config.load()
    stop = threading.Event()
    threading.Thread(target=tls.watch, args=(config.ssl, settings.console_secrets, stop), daemon=True).start()
    server = uvicorn.Server(config)
    server.run()
    stop.set()
    return 0 if server.started else 3


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.console")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="lance la console web, en HTTPS")
    c = sub.add_parser("create-instance", help="crée une instance et son propriétaire")
    c.add_argument("id", help="identifiant figé : minuscules, chiffres, tirets (nom du dossier)")
    c.add_argument("--name", help="nom affiché (défaut : l'identifiant)")
    c.add_argument("--owner", required=True, help="identifiant de connexion du propriétaire")
    c.add_argument("--owner-name", help="nom du propriétaire")
    c.add_argument("--email", help="adresse e-mail du propriétaire")
    sub.add_parser("list", help="instances du registre")
    r = sub.add_parser("reset-password", help="nouveau mot de passe temporaire pour un compte")
    r.add_argument("username")
    r2 = sub.add_parser("reset-2fa", help="retire la double authentification d'un compte")
    r2.add_argument("username")
    m = sub.add_parser("create-manager", help="crée un gestionnaire de la console web")
    m.add_argument("username")
    m.add_argument("--name", help="nom du gestionnaire")
    rm = sub.add_parser("reset-manager", help="nouveau mot de passe temporaire pour un gestionnaire")
    rm.add_argument("username")
    li = sub.add_parser("instances", help="instances et ce qu'il faut sauvegarder de chacune")
    li.add_argument("--json", action="store_true", help="sortie JSON (pour Homelab Manager)")
    bp = sub.add_parser("backup-prepare", help="gèle une instance et écrit l'instantané de sa base")
    which = bp.add_mutually_exclusive_group(required=True)
    which.add_argument("--instance")
    which.add_argument("--core", action="store_true", help="instantané de la base commune")
    bp.add_argument("--wait", type=float, default=1800.0, help="attente maximale du gel, en secondes")
    bp.add_argument("--hours", type=float, default=backup.FREEZE_HOURS, help="dégel automatique après ce délai")
    br = sub.add_parser("backup-release", help="dégèle une instance après son envoi")
    br.add_argument("--instance", required=True)
    rc = sub.add_parser("restore-check", help="vérifie une instance restaurée dans un dossier")
    rc.add_argument("folder", type=Path, help="dossier qui contient library/, state/…")
    args = p.parse_args(argv)

    if args.cmd == "restore-check":  # aucune base du serveur n'est ouverte : le dossier restauré seul
        report = backup.check_restore(args.folder)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    settings = Settings.from_env()
    if args.cmd == "serve":
        return serve(settings)
    core = open_core(settings)
    hosting, managers = Hosting(core, settings), ManagerAuth(core)
    registry = hosting.registry
    try:
        match args.cmd:
            case "create-instance":
                record, user, password = hosting.create_instance(
                    args.id, args.name, owner=args.owner, owner_name=args.owner_name, email=args.email
                )
                _banner(
                    f"instance « {record.name} » créée",
                    [
                        f"Dossier :        {registry.paths(record.id).library.parent}",
                        f"Propriétaire :   {user.username}",
                        f"Mot de passe :   {password}",
                        "Temporaire, affiché une seule fois : à remplacer à la première connexion.",
                        "Galadriel la sert dès maintenant, sans redémarrage.",
                    ],
                )
            case "list":
                with core.session() as s:
                    counts = dict(s.execute(select(User.instance_id, func.count()).group_by(User.instance_id)).all())
                for inst in registry.list():
                    print(f"{inst.id}\t{inst.name}\t{counts.get(inst.id, 0)} compte(s)\t{inst.created_at:%Y-%m-%d}")
            case "reset-password" | "reset-2fa":
                with core.session() as s:
                    user = s.scalar(select(User).where(User.username == args.username.strip().lower()))
                if user is None:
                    raise AuthError("user_not_found", 404)
                if args.cmd == "reset-2fa":
                    hosting.reset_two_factor(user)
                    _banner(
                        "double authentification réinitialisée",
                        [
                            f"Instance :       {user.instance_id}",
                            f"Compte :         {user.username}",
                            "Le mot de passe ne change pas ; les sessions ouvertes du compte sont fermées.",
                        ],
                    )
                    return 0
                password = hosting.reset_account(user)
                _banner(
                    "mot de passe temporaire",
                    [
                        f"Instance :       {user.instance_id}",
                        f"Compte :         {user.username}",
                        f"Mot de passe :   {password}",
                        "À remplacer à la connexion ; les sessions ouvertes du compte sont fermées.",
                    ],
                )
            case "instances":
                records = registry.list()
                if args.json:
                    print(json.dumps(backup.describe(settings.roots, records), indent=2))
                else:
                    for inst in records:
                        print(f"{inst.id}\t{inst.name}")
            case "backup-prepare" | "backup-release":
                if args.cmd == "backup-prepare" and args.core:
                    print(json.dumps({"snapshot": str(backup.snapshot_core(settings.core_db))}))
                    return 0
                if registry.get(args.instance) is None:
                    raise RegistryError(f"instance inconnue : {args.instance}")
                paths = InstancePaths.under(settings.roots, args.instance)
                idle = not registry.is_open(args.instance)
                if args.cmd == "backup-prepare":
                    print(json.dumps(backup.prepare(paths, wait=args.wait, hours=args.hours, idle=idle)))
                else:
                    if idle:
                        backup.Freeze(paths).held.unlink(missing_ok=True)
                    backup.release(paths)
                    print(json.dumps({"released": True}))
            case "create-manager" | "reset-manager":
                if args.cmd == "create-manager":
                    manager, password = managers.create(args.username, args.name)
                    hosting.record(None, "manager_created", None, f"Gestionnaire {manager.username} créé")
                else:
                    manager = managers.find(args.username)
                    password = managers.reset_password(manager.id)
                    hosting.record(
                        None, "password_reset", None, f"Mot de passe du gestionnaire {manager.username} réinitialisé"
                    )
                _banner(
                    "gestionnaire de la console",
                    [
                        f"Identifiant :    {manager.username}",
                        f"Mot de passe :   {password}",
                        "Temporaire, affiché une seule fois : à remplacer à la première connexion.",
                    ],
                )
    except (RegistryError, AuthError, backup.BackupError) as e:
        print(f"refusé : {e}", file=sys.stderr)
        return 2
    finally:
        core.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
