"""L'application que servent les navigateurs (homelab#459) : connexion, sessions, liens reçus par e-mail, ouverture d'un
lien secret, interface.

Tout le reste de l'API appartient à une instance et lui est transmis (`hub.InstanceRoute`). Aucune route d'ici ne
touche à une photothèque.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.staticfiles import StaticFiles

from .auth.api import create_recovery_router, create_session_router, guard
from .auth.passkeys import Passkeys
from .auth.service import Accounts
from .auth.twofactor import TwoFactor
from .auth.twofactor_api import SignIn, create_account_router, create_passkey_router, create_step_router
from .auth.vault import open_vault
from .config import Settings
from .db import Database
from .errors import install_validation_handler
from .hub import Hub, InstanceRoute
from .metadata import exiftool_available
from .registry import open_core
from .shares import create_link_router


class Interface(StaticFiles):
    """L'interface construite. La page est revalidée à chaque ouverture : sans cela, le navigateur peut afficher des
    heures durant celle d'avant une mise à jour (homelab#419). Ses fichiers ont une empreinte dans leur nom."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        if str(args[0] if args else kwargs["full_path"]).endswith(".html"):
            response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.check_writable()
    # Deux bases communes, migrées au démarrage : registre, comptes et sessions ; lieux GeoNames (lus seulement).
    # Chaque instance a la sienne, ouverte par le hub.
    core = open_core(settings)
    vault = open_vault(settings, core)  # double authentification (homelab#419) : refuse de démarrer sans la bonne clé
    geo = Database(settings.geo_url, "geo")
    geo.upgrade()
    hub = Hub(core, geo, settings, vault)
    # Les comptes de toutes les instances, pour la connexion et les sessions seulement.
    accounts = Accounts(core, **hub.account_options)
    accounts.purge_expired()
    hub.open_all()
    hub.freezer.start()  # gel d'une instance demandé par la sauvegarde (homelab#462)
    hub.notifier.start()  # photos en attente dans la boîte d'arrivée (homelab#472)
    hub.transfers.start()  # boîte d'arrivée vers l'atelier du PC GalWin (homelab#507)
    if not hub.registry.list():
        logging.getLogger("galadriel").warning(
            "aucune instance : créer la première dans la console web (port 8010 ; avec make dev : 5174)"
        )

    # Garde globale : chaque route de l'API est classée dans auth/policy.py, tout le reste est refusé.
    app = FastAPI(title="Galadriel", version="0.1.0", dependencies=[Depends(guard(accounts, settings))])
    app.state.core, app.state.geo, app.state.auth, app.state.hub = core, geo, accounts, hub
    install_validation_handler(app)
    two_factor, sign_in = TwoFactor(accounts, vault), SignIn(accounts, settings)
    passkeys = Passkeys(accounts)
    app.include_router(create_session_router(accounts, settings, sign_in=sign_in, passkey_origin=passkeys.origin))
    app.include_router(create_recovery_router(accounts, settings, sign_in))
    app.include_router(create_step_router(sign_in, two_factor))
    app.include_router(create_account_router(two_factor, settings))
    app.include_router(create_passkey_router(passkeys, sign_in, settings))
    app.include_router(create_link_router(lambda: [served.shares for served in hub.all()], settings))

    @app.get("/api/health")
    def health():
        return {"status": "ok", "exiftool": exiftool_available()}

    app.router.routes.append(InstanceRoute(hub, accounts, settings))  # après les routes d'ici, avant l'interface

    static = os.environ.get("GALADRIEL_STATIC")
    if static and Path(static).is_dir():
        app.mount("/", Interface(directory=static, html=True), name="web")
    return app
