"""Application web de la console : `python -m app.console serve`, en HTTPS (`tls.py`).

Même image que Galadriel, autre processus, autre port, jamais publié derrière le proxy (docs/architecture.md). Elle
démarre sans aucune instance : c'est elle qui crée la première. Elle seule envoie les e-mails de la file (`app/mail/`).

Garde : toute route demande une session de gestionnaire, sauf celles de `PUBLIC`. Parmi elles, `/api/auth/setup` crée
le premier gestionnaire et se ferme dès qu'il y en a un.
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import server_settings
from ..auth.api import (
    client_ip,
    create_session_router,
    http_error,
    require_session,
    route_pattern,
    set_session_cookie,
)
from ..auth.sessions import AuthError
from ..config import Settings
from ..db.core import Manager
from ..errors import install_validation_handler
from ..mail.config import MailSettings
from ..mail.sender import Mailer
from ..registry import RegistryError, open_core
from ..sync.syncthing import SyncthingSettings
from ..sync.worker import Reconciler
from .hosting import DELETED, Hosting, owner_dto
from .mails import create_mail_router
from .managers import COOKIE, ManagerAuth, manager_dto
from .secret_file import SecretFile
from .server import create_settings_router
from .syncthing import create_syncthing_router

log = logging.getLogger("galadriel.console")

PUBLIC = {
    ("GET", "/"),  # la page, sans aucune donnée
    ("GET", "/api/health"),
    ("GET", "/api/auth/status"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/setup"),  # seulement tant qu'il n'y a aucun gestionnaire
}


class Setup(BaseModel):
    username: str = Field(max_length=200)
    name: str | None = Field(default=None, max_length=120)
    password: str = Field(max_length=1000)


class NewInstance(BaseModel):
    id: str = Field(max_length=32)
    name: str = Field(max_length=120)
    owner: str = Field(max_length=200)
    owner_name: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, max_length=254)


class InstancePatch(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    disabled: bool | None = None


class OwnerPatch(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, max_length=254)  # "" efface l'adresse


class Deletion(BaseModel):
    confirm: str = Field(default="", max_length=32)


def _current(request: Request) -> Manager:
    return request.state.user


CurrentManager = Annotated[Manager, Depends(_current)]


@contextmanager
def refusals():
    """Traduit les refus de `Hosting` en réponses HTTP."""
    try:
        yield
    except AuthError as e:
        raise http_error(e) from None
    except RegistryError as e:
        raise HTTPException(e.status, str(e)) from None


def create_router(hosting: Hosting) -> APIRouter:
    router = APIRouter()

    @router.get("/api/instances")
    def overview():
        return hosting.overview()

    @router.post("/api/instances", status_code=201)
    def create_instance(body: NewInstance, manager: CurrentManager):
        try:
            record, user, password = hosting.create_instance(
                body.id,
                body.name,
                owner=body.owner,
                owner_name=body.owner_name,
                email=body.email,
                by=manager.username,
                invite=True,
            )
        except AuthError as e:
            raise http_error(e) from None
        except RegistryError as e:
            raise HTTPException(e.status, str(e)) from None
        return {"id": record.id, "name": record.name, "owner": owner_dto(user), "temporary_password": password}

    @router.patch("/api/instances/{instance_id}")
    def update_instance(instance_id: str, body: InstancePatch, manager: CurrentManager):
        with refusals():
            if body.name is not None:
                hosting.rename(instance_id, body.name, by=manager.username)
            if body.disabled is not None:
                hosting.set_disabled(instance_id, body.disabled, by=manager.username)
            record = hosting.registry.require(instance_id)
        return {"id": record.id, "name": record.name, "disabled": record.disabled_at is not None}

    @router.get("/api/instances/{instance_id}/content")
    def content(instance_id: str):
        with refusals():
            return hosting.content(instance_id)

    @router.delete("/api/instances/{instance_id}")
    def delete_instance(instance_id: str, body: Deletion, manager: CurrentManager):
        with refusals():
            aside = hosting.delete_instance(instance_id, body.confirm, by=manager.username)
        return {"moved_to": f"{DELETED}/{aside}"}

    @router.patch("/api/instances/{instance_id}/owners/{user_id}")
    def update_owner(instance_id: str, user_id: int, body: OwnerPatch, manager: CurrentManager):
        with refusals():
            user, invited = hosting.update_owner(
                instance_id, user_id, name=body.name, email=body.email, by=manager.username
            )
        return {**owner_dto(user), "invited": invited}

    @router.post("/api/instances/{instance_id}/owners/{user_id}/send-link")
    def send_owner_link(instance_id: str, user_id: int, manager: CurrentManager):
        try:
            user = hosting.send_owner_link(instance_id, user_id, by=manager.username)
        except AuthError as e:
            raise http_error(e) from None
        return owner_dto(user)

    @router.post("/api/instances/{instance_id}/owners/{user_id}/reset-2fa")
    def reset_owner_two_factor(instance_id: str, user_id: int, manager: CurrentManager):
        with refusals():
            return owner_dto(hosting.reset_owner_two_factor(instance_id, user_id, by=manager.username))

    @router.get("/api/journal")
    def journal():
        return [
            {
                "id": e.id,
                "at": e.at,
                "manager": e.manager,
                "kind": e.kind,
                "instance_id": e.instance_id,
                "summary": e.summary,
            }
            for e in hosting.journal()
        ]

    return router


def create_setup_router(auth: ManagerAuth, hosting: Hosting, settings: Settings) -> APIRouter:
    router = APIRouter()

    @router.post("/api/auth/setup", status_code=201)
    def setup(body: Setup, request: Request, response: Response):
        # sans session, SameSite ne protège pas : un autre site ne doit pas pouvoir poster ce formulaire. En http, le
        # navigateur n'envoie pas Sec-Fetch-Site, mais il ne laisse pas un autre site envoyer du JSON.
        json_body = request.headers.get("content-type", "").startswith("application/json")
        if not json_body or request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(403, "cross_site")
        try:
            manager = auth.create_first(body.username, body.password, body.name)
        except AuthError as e:
            raise http_error(e) from None
        hosting.record(None, "manager_created", None, f"Gestionnaire {manager.username} créé au premier démarrage")
        log.warning("premier gestionnaire %r créé depuis %s", manager.username, client_ip(request, settings))
        token = auth.open_session(manager, client_ip(request, settings), request.headers.get("user-agent"))
        set_session_cookie(auth, settings, request, response, token, COOKIE)
        return manager_dto(manager)

    return router


def create_app(
    settings: Settings | None = None,
    mail: MailSettings | None = None,
    syncthing: SyncthingSettings | None = None,
    syncthing_client=None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.check_writable(console=True)
    secrets = SecretFile(settings.console_secrets)
    core = open_core(settings)
    auth = ManagerAuth(core, idle_hours=settings.session_idle_hours, max_days=settings.session_max_days)
    if mail is None:
        public_url = os.environ.get("GALADRIEL_PUBLIC_URL", "").strip().rstrip("/")
        mail = MailSettings(**secrets.get("smtp"), public_url=public_url)
    mailer = Mailer(core, mail)
    mailer.use_public_url(server_settings.read(core).public_url)
    hosting = Hosting(core, settings, mailer)
    # Synchro du téléphone (homelab#471) : la console seule détient la clé de l'API de Syncthing.
    syncthing = syncthing or SyncthingSettings(**secrets.get("syncthing"))
    sync = Reconciler(core, settings.roots, syncthing, client=syncthing_client)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        mailer.start()
        sync.start()
        yield
        sync.stop()
        mailer.stop()

    def guard(request: Request) -> None:
        pattern = route_pattern(request)
        if (request.method, pattern) not in PUBLIC:
            require_session(auth, settings, request, pattern, COOKIE)

    app = FastAPI(
        title="Galadriel, console",
        dependencies=[Depends(guard)],
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.core, app.state.auth, app.state.hosting, app.state.mailer = core, auth, hosting, mailer
    app.state.sync = sync
    install_validation_handler(app)
    auth.purge_expired()
    if auth.count_accounts() == 0:
        log.warning("aucun gestionnaire : ouvrir la console pour créer le premier (réseau local seulement)")

    app.include_router(create_session_router(auth, settings, cookie=COOKIE, dto=manager_dto))
    app.include_router(create_setup_router(auth, hosting, settings))
    app.include_router(create_router(hosting))
    app.include_router(create_mail_router(mailer, auth, hosting, secrets))
    app.include_router(create_settings_router(hosting, mailer))
    app.include_router(create_syncthing_router(sync, hosting, secrets))

    @app.get("/api/health")
    def health():
        return {"status": "ok"}

    static = os.environ.get("GALADRIEL_CONSOLE_STATIC")
    if static and (Path(static) / "console.html").is_file():

        @app.get("/", include_in_schema=False)
        def page():
            return FileResponse(Path(static) / "console.html", headers={"Cache-Control": "no-cache"})

        app.mount("/assets", StaticFiles(directory=Path(static) / "assets"), name="assets")
    return app
