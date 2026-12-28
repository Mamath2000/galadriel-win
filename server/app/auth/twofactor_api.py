"""Routes de la double authentification (homelab#419), application frontale : étapes de connexion et « Mon compte ».

`SignIn` termine toute connexion (mot de passe, lien reçu par e-mail, code) : il ouvre la session à l'étape qui convient
et ne dit rien du compte avant la dernière."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ..config import Settings
from ..db.core import User
from . import devices
from .api import (
    CurrentUser,
    client_ip,
    cookie_secure,
    recognise_browser,
    set_session_cookie,
    user_dto,
)
from .limits import ip_key
from .passkeys import Passkeys
from .service import Accounts
from .sessions import FULL, AuthError
from .twofactor import TwoFactor


class Code(BaseModel):
    code: str = Field(max_length=40)  # de l'application, ou de secours


class Credential(BaseModel):
    credential: dict  # réponse du navigateur, vérifiée par `webauthn`


class NewPasskey(Credential):
    name: str = Field(max_length=60)


class Password(BaseModel):
    password: str = Field(max_length=1000)


class SignIn:
    def __init__(self, accounts: Accounts, settings: Settings):
        self.accounts, self.settings = accounts, settings

    def __call__(
        self,
        request: Request,
        response: Response,
        user: User,
        *,
        factor: bool = False,
        replace: str | None = None,
        announce: bool = True,
        how: str = "mot de passe",
    ) -> dict:
        token, stage = self.accounts.enter(
            user,
            ip_key(client_ip(request, self.settings)),
            request.headers.get("user-agent"),
            factor=factor,
            trusted=request.cookies.get(devices.cookie_name(user.id)),
            replace=replace,
            how=how,
        )
        set_session_cookie(self.accounts, self.settings, request, response, token)
        if stage != FULL:
            return {"step": stage}
        recognise_browser(self.accounts, self.settings, request, response, user, announce=announce)
        return {"step": FULL, **user_dto(user)}


def create_step_router(sign_in: SignIn, two_factor: TwoFactor) -> APIRouter:
    """Étapes d'une connexion : la garde n'y laisse entrer que la session en attente de cette étape."""
    router = APIRouter()

    @router.post("/api/auth/totp")
    def totp_step(body: Code, request: Request, response: Response, user: CurrentUser):
        two_factor.check_code(user, body.code)
        return sign_in(request, response, user, factor=True, replace=request.state.session_id, how="code")

    @router.post("/api/auth/enroll/setup")
    def enroll_setup(user: CurrentUser):
        """Le mot de passe vient d'être donné : cette session de 15 minutes en est la preuve."""
        return two_factor.setup(user)

    @router.post("/api/auth/enroll/enable")
    def enroll_enable(body: Code, request: Request, response: Response, user: CurrentUser):
        codes = two_factor.enable(user, body.code, request.state.session_id)
        user = two_factor.accounts.get_user(user.id)
        answer = sign_in(request, response, user, factor=True, replace=request.state.session_id, how="activation")
        return {**answer, "recovery_codes": codes}

    return router


def create_account_router(two_factor: TwoFactor, settings: Settings) -> APIRouter:
    """« Mon compte » : activer, désactiver, codes de secours, appareils de confiance."""

    def available() -> None:
        if not two_factor.available:
            raise AuthError("two_factor_unavailable", 409)

    router = APIRouter()
    available_only = [Depends(available)]

    @router.get("/api/account/security")
    def security(user: CurrentUser):
        return two_factor.state(user)

    @router.post("/api/account/totp/setup", dependencies=available_only)
    def setup(body: Password, user: CurrentUser):
        two_factor.accounts.confirm_password(user, body.password)
        return two_factor.setup(user)

    @router.post("/api/account/totp/enable", dependencies=available_only)
    def enable(body: Code, request: Request, user: CurrentUser):
        return {"recovery_codes": two_factor.enable(user, body.code, request.state.session_id)}

    @router.post("/api/account/totp/disable", dependencies=available_only)
    def disable(body: Password, user: CurrentUser):
        two_factor.disable(user, body.password)
        return {"ok": True}

    @router.post("/api/account/recovery-codes", dependencies=available_only)
    def recovery_codes(body: Password, user: CurrentUser):
        return {"recovery_codes": two_factor.renew_recovery_codes(user, body.password)}

    @router.post("/api/auth/trust")
    def trust(request: Request, response: Response, user: CurrentUser):
        """« Faire confiance à cet appareil ? », juste après une connexion par code."""
        ip = ip_key(client_ip(request, settings))
        token, days = two_factor.trust(
            user, request.state.session_id, ip=ip, user_agent=request.headers.get("user-agent")
        )
        response.set_cookie(
            devices.cookie_name(user.id),
            token,
            httponly=True,
            samesite="strict",
            secure=cookie_secure(request, settings),
            path=devices.PATH,
            max_age=days * 86400,
        )
        return {"days": days}

    @router.delete("/api/account/devices/{trusted_id}")
    def forget_device(trusted_id: str, user: CurrentUser):
        two_factor.forget_device(user, trusted_id)
        return {"ok": True}

    return router


def create_passkey_router(passkeys: Passkeys, sign_in: SignIn, settings: Settings) -> APIRouter:
    """Clés d'accès : connexion sans identifiant, puis « Mon compte »."""
    router = APIRouter()

    @router.post("/api/auth/passkey/options")
    def login_options(request: Request):
        return passkeys.start_login(ip_key(client_ip(request, settings)))

    @router.post("/api/auth/passkey")
    def login(body: Credential, request: Request, response: Response):
        user = passkeys.login(body.credential, ip_key(client_ip(request, settings)))
        return sign_in(request, response, user, factor=True, how="clé d'accès")

    @router.get("/api/account/passkeys")
    def listing(user: CurrentUser):
        return {"origin": passkeys.origin(), "passkeys": passkeys.listing(user)}

    @router.post("/api/account/passkeys/options")
    def options(body: Password, user: CurrentUser):
        return passkeys.start_adding(user, body.password)

    @router.post("/api/account/passkeys", status_code=201)
    def add(body: NewPasskey, user: CurrentUser):
        passkeys.add(user, body.name, body.credential)
        return {"ok": True}

    @router.delete("/api/account/passkeys/{passkey_id}")
    def remove(passkey_id: str, user: CurrentUser):
        passkeys.remove(user, passkey_id)
        return {"ok": True}

    return router


class Policy(BaseModel):
    require_2fa: bool
    trusted_days: int = Field(ge=1, le=90)


def create_policy_router(two_factor: TwoFactor, instance: str, audit: Callable[[str, str], None]) -> APIRouter:
    """Paramètres › Sécurité, pour le propriétaire de l'instance."""
    router = APIRouter()

    @router.get("/api/settings/security")
    def policy():
        return two_factor.policy(instance)

    @router.put("/api/settings/security")
    def set_policy(body: Policy, acting: CurrentUser):
        try:
            changes = two_factor.set_policy(instance, require=body.require_2fa, days=body.trusted_days)
        except AuthError as e:
            if e.code != "two_factor_missing":
                raise
            missing = two_factor.policy(instance)["missing"]
            return JSONResponse({"detail": e.code, "missing": missing}, status_code=e.status)
        for change in changes:
            audit(acting.username, change)
        return two_factor.policy(instance)

    return router


__all__ = ["create_passkey_router", "SignIn", "create_account_router", "create_policy_router", "create_step_router"]
