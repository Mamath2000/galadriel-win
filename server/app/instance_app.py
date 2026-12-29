"""L'application d'une instance : toutes les routes qui touchent à sa photothèque, à ses comptes et à ses partages.

Construite une fois par instance ouverte (`hub.Hub`) : une route n'a accès qu'aux objets reçus ici. Elle n'est jamais
exposée directement : `hub.InstanceRoute` lui transmet les requêtes de ses comptes et de ses partages. La connexion, les
sessions, l'ouverture d'un lien secret et l'interface sont dans l'application frontale (`main.py`).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel

from .archive import create_router as archive_router
from .atelier.api import create_router as atelier_router
from .audit import record
from .auth.api import CurrentUser, guard
from .auth.api import create_router as users_router
from .auth.policy import EDITOR_ONLY
from .auth.service import AuthService
from .auth.twofactor import TwoFactor
from .auth.twofactor_api import create_policy_router
from .config import Settings
from .db import Database
from .db.core import User
from .duplicates.api import create_router as duplicates_router
from .errors import install_validation_handler
from .geo.job import ImportJob
from .instance import Instance
from .library.api import create_router as library_router
from .library.folder_edit import FolderEdit
from .library.folder_edit import create_router as folder_edit_router
from .library.ops_api import create_router as ops_router
from .library.ops_api import create_trash_router as trash_router
from .library.publish import create_router as publish_router
from .metadata import exiftool_available
from .overview import Overview
from .overview import create_router as overview_router
from .people.api import create_router as people_router
from .shares import Shares
from .shares import create_router as shares_router
from .sync.api import create_router as sync_router
from .sync.requests import SyncSettings


class Notifications(BaseModel):
    inbox: bool


def create_instance_app(
    instance: Instance,
    auth: AuthService,
    shares: Shares,
    geo: Database,
    settings: Settings,
    two_factor: TwoFactor,
) -> FastAPI:
    # Garde globale : chaque route de l'API est classée dans auth/policy.py, tout le reste est refusé. Le jeton du
    # poste GalWin (niveau `station`, homelab#507) est vérifié dans la base commune, pour cette instance seulement.
    sync = SyncSettings(auth.db, instance.id, confirm=auth.confirm_password)
    app = FastAPI(
        title=f"Galadriel, instance {instance.id}",
        dependencies=[Depends(guard(auth, settings, sync.station_user))],
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    install_validation_handler(app)
    db, paths = instance.db, instance.paths

    @app.middleware("http")
    async def frozen_for_backup(request: Request, call_next):
        """Pendant une sauvegarde (homelab#462, quelques minutes) : la consultation continue, les écritures attendent.
        Les aperçus (`…/preview`), la recherche d'un destinataire et la vérification de l'archive ne font que lire."""
        if (
            instance.frozen
            and request.method not in ("GET", "HEAD", "OPTIONS")
            and not request.url.path.endswith("/preview")
            and request.url.path not in ("/api/shares/recipient", "/api/archive/check")
        ):
            return JSONResponse({"detail": "backup_in_progress"}, status_code=503, headers={"Retry-After": "120"})
        return await call_next(request)

    scan_job, runner = instance.scan_job, instance.plan_run

    def include(router: APIRouter, **kwargs) -> None:
        """Sur le serveur (`viewer`, homelab#509), sans les routes du moteur local : elles n'existent pas (404)."""
        if not settings.editor:
            _drop(router.routes)
        app.include_router(router, **kwargs)

    def account_event(by: str, summary: str) -> None:
        record(db, by, "account", summary)

    include(users_router(auth, account_event, two_factor.reset))
    include(create_policy_router(two_factor, instance.id, account_event))
    include(
        library_router(
            db,
            paths.library,
            paths.thumbs,
            paths.library_previews,
            scan_job,
            journal=instance.ops.journal,
        )
    )

    # Partages (homelab#426, #427) : gestion (propriétaire), et consultation limitée au périmètre du partage
    # (le même code que la bibliothèque, monté une seconde fois sans ses routes d'écriture).
    shares_admin, shares_info = shares_router(shares)
    include(shares_admin)
    include(shares_info, dependencies=[Depends(shares.guard)])
    include(
        library_router(
            db,
            paths.library,
            paths.thumbs,
            paths.library_previews,
            None,
            prefix="/api/shared/{share_id}",
            shared=True,
            deliver=shares.bridge.deliver if shares.bridge is not None else None,
        ),
        dependencies=[Depends(shares.guard)],
    )
    include(ops_router(instance.ops))
    include(trash_router(instance.ops))
    include(folder_edit_router(FolderEdit(instance.ops, instance.people), scan_job))
    # Publication vers le serveur (homelab#508), moteur local seulement : aperçu, préparation, fin.
    include(publish_router(db, paths.library, paths.state, instance.trash))
    include(
        atelier_router(
            instance.inbox,
            instance.previews,
            paths.library,
            runner,
            instance.recent_places,
            geonames=geo,
            geo_import=ImportJob(geo, settings.geonames),
            people=instance.people.atelier if settings.editor else None,
            duplicates=instance.duplicates if settings.editor else None,
        )
    )

    # Personnes sur les photos, moteur local seulement ; les écritures interrompues par un arrêt reprennent.
    include(people_router(instance.people, db))
    if settings.editor:
        runner.people = instance.people.atelier
        instance.people.resume()

    # Doublons (homelab#515), moteur local seulement : empreintes calculées après chaque scan et chaque export.
    include(duplicates_router(instance.duplicates))
    if settings.editor:
        scan_job.after = instance.duplicates.after_scan
        runner.after = instance.duplicates.refresh
        instance.ops.notify = lambda _op: instance.duplicates.refresh()  # photos supprimées, déplacées ou restaurées
        instance.duplicates.resume()

    # Archive envoyée par GalWin (homelab#507) : originaux, RAW et JSON, en ajout seulement.
    include(archive_router(paths.archive))

    # Synchro du téléphone (homelab#471) : état voulu et demandes dans la base commune, appliqués par la console.
    # Le PC GalWin (homelab#507) : appairage, et transfert de la boîte d'arrivée vers l'atelier qu'il partage.
    include(sync_router(sync, instance.transfer, lambda: instance.frozen, paths, auth.factor_is_recent))

    # État et journal de l'instance, pour son propriétaire.
    include(overview_router(Overview(instance, auth.db)))

    @app.put("/api/account/notifications")
    def notifications(body: Notifications, user: CurrentUser):
        """Préférences d'e-mail du compte : photos en attente dans la boîte d'arrivée (propriétaire, homelab#472)."""
        with auth.db.session() as s:
            row = s.get(User, user.id)
            row.notify_inbox = body.inbox
        return {"inbox": body.inbox}

    @app.post("/api/library/scan", status_code=202)
    def start_scan():
        """Lance l'indexation de la bibliothèque en tâche de fond (incrémentale)."""
        if not paths.library.is_dir():
            raise HTTPException(503, "bibliothèque introuvable")
        if not exiftool_available():
            raise HTTPException(503, "exiftool absent")
        if runner.running:
            raise HTTPException(409, "une exécution du plan est en cours")
        if not scan_job.start():
            raise HTTPException(409, "un scan est déjà en cours")
        return scan_job.status()

    @app.get("/api/library/scan/report")
    def library_scan_report():
        """Ce que le dernier scan a trouvé, photo par photo : ajoutées, modifiées, renommées, disparues."""
        return scan_job.report()

    @app.get("/api/library/scan")
    def scan_status():
        return scan_job.status()

    return app


def _drop(routes: list) -> None:
    """Retire d'un routeur, avant de l'inclure, les routes du moteur local (`EDITOR_ONLY`). Une route à plusieurs
    méthodes ne garde que celles qui restent."""
    kept = []
    for route in routes:
        if isinstance(route, APIRoute):
            route.methods = {m for m in route.methods if (m, route.path) not in EDITOR_ONLY}
            if not route.methods:
                continue
        kept.append(route)
    routes[:] = kept
