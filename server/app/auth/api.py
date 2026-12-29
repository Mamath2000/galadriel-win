"""API des comptes : `/api/auth/*`, `/api/account/*`, `/api/users/*`, et la garde de toutes les routes.

La garde est une dépendance globale de l'application (`guard`) : elle lit le motif de la route correspondante, le
classe avec `policy.ROUTES` (tout ce qui n'est pas classé est refusé), authentifie par le cookie de session et vérifie
le profil. Les droits sont vérifiés par le serveur sur chaque requête : l'interface ne fait que masquer.

La console (`app/console/app.py`) reprend `require_session` et `create_session_router` avec son propre cookie et ses
propres comptes.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..config import Settings
from ..db.core import User, UserProfile
from ..mail.queue import mail_enabled
from ..version import app_version
from .limits import FailureLimiter, ip_key
from .policy import ALLOWED_BEFORE_PASSWORD_CHANGE, authorize, level_of
from .service import Accounts, AuthError, AuthService
from .sessions import ENROLL, FULL, STAGES, TOTP, SessionService

log = logging.getLogger("galadriel.auth")

COOKIE = "galadriel_session"
# Reconnaît un navigateur d'une connexion à l'autre, pour n'alerter que des nouveaux ; ne donne aucun droit.
BROWSER_COOKIE = "galadriel_browser"
BROWSER_DAYS = 400  # le maximum qu'accepte un navigateur
# Envoyé par l'interface sur ce qu'elle demande sans que personne s'en serve (rafraîchissements) :
# la session reste telle quelle.
BACKGROUND_HEADER = "x-galadriel-background"


def _trusted_proxy(request: Request, settings: Settings) -> bool:
    return bool(settings.trust_proxy) and request.client is not None and request.client.host == settings.trust_proxy


def client_ip(request: Request, settings: Settings) -> str:
    host = request.client.host if request.client else ""
    if _trusted_proxy(request, settings):
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            # le dernier maillon est celui que le proxy de confiance a ajouté lui-même
            return forwarded.split(",")[-1].strip() or host
    return host


def cookie_secure(request: Request, settings: Settings) -> bool:
    if settings.cookie_secure is not None:
        return settings.cookie_secure
    scheme = request.url.scheme
    if _trusted_proxy(request, settings):
        scheme = request.headers.get("x-forwarded-proto", scheme).split(",")[-1].strip()
    return scheme == "https"


def user_dto(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "name": user.name,
        "profile": user.profile.value,
        "must_change_password": bool(user.must_change_password),
        "activated": user.password_hash is not None,  # faux : invité, n'a pas encore choisi son mot de passe
        "created_at": user.created_at,
        "last_login_at": user.last_login_at,
        "notify_inbox": bool(user.notify_inbox),
        "two_factor": user.totp_enabled_at is not None,
    }


def http_error(e: AuthError) -> HTTPException:
    headers = {"Retry-After": str(e.retry_after)} if e.retry_after else None
    return HTTPException(e.status, e.code, headers=headers)


def read_session(
    auth: SessionService,
    settings: Settings,
    request: Request,
    cookie: str = COOKIE,
    *,
    touch: bool = True,
    stages: tuple[str, ...] = (FULL,),
) -> tuple | None:
    """Compte et identifiant de la session du cookie, ou None. `touch=False` : ne compte pas comme une utilisation.
    `stages` : étapes acceptées ; une session en attente est inconnue de tout ce qui ne le demande pas."""
    return auth.session_user(
        request.cookies.get(cookie),
        ip=client_ip(request, settings),
        user_agent=request.headers.get("user-agent"),
        background=not touch or request.headers.get(BACKGROUND_HEADER) == "1",
        stages=stages,
    )


def require_session(
    auth: SessionService,
    settings: Settings,
    request: Request,
    pattern: str,
    cookie: str = COOKIE,
    stages: tuple[str, ...] = (FULL,),
) -> Any:
    """Le compte connecté, posé dans `request.state` ; sinon 401, ou 403 si la requête vient d'un autre site ou si le
    mot de passe temporaire est encore à remplacer (après le second facteur, donc jamais dans une étape en attente)."""
    found = read_session(auth, settings, request, cookie, stages=stages)
    if found is None:
        if FULL not in stages and read_session(auth, settings, request, cookie, touch=False) is not None:
            raise HTTPException(403, "forbidden")  # déjà connecté : cette étape est passée
        raise HTTPException(401, "unauthorized")
    user, session_id = found
    # l'attribut SameSite=Strict du cookie fait l'essentiel ; en plus, une requête qui modifie quelque chose et que
    # le navigateur dit venir d'un autre site est refusée
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "cross_site")
    if (
        stages == (FULL,)
        and user.must_change_password
        and (request.method, pattern) not in ALLOWED_BEFORE_PASSWORD_CHANGE
    ):
        raise HTTPException(403, "password_change_required")
    request.state.user = user
    request.state.session_id = session_id
    return user


def route_pattern(request: Request) -> str:
    """Motif de la route correspondante (`/api/users/{user_id}`)."""
    route = request.scope.get("route")
    return getattr(route, "path", None) or getattr(route, "path_format", "")


def bearer(request: Request) -> str | None:
    """Jeton de l'en-tête `Authorization: Bearer …` (le poste GalWin, homelab#507), ou None."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return (token.strip() or None) if scheme.lower() == "bearer" else None


def guard(auth: SessionService, settings: Settings, station: Callable[[str], User | None] | None = None):
    """Dépendance globale : authentifie et autorise chaque requête, sinon 401 / 403. `station(jeton)` : le propriétaire
    au nom duquel agit le poste GalWin de ce jeton, ou None (niveau `station`)."""

    def check(request: Request) -> None:
        pattern = route_pattern(request)
        method = request.method
        level = level_of(method, pattern)
        if level is None:
            # route non classée : refusée à tous, propriétaire compris (voir policy.py)
            raise HTTPException(403, "forbidden")
        if level == "public":
            return
        if level == "shared":
            # La garde du partage décide (dépendance de la route) ; la session, si elle existe, l'identifie.
            seen = read_session(auth, settings, request)
            if seen is None:
                # compte d'une autre instance, reconnu par l'aiguillage du hub (homelab#461) : il n'a ici que les
                # droits que lui donne le partage (compte nommé)
                seen = getattr(request.state, "visitor", None)
            if seen is not None and not seen[0].must_change_password:
                request.state.user, request.state.session_id = seen
            return
        token = bearer(request) if level == "station" else None
        if token is not None:
            # jeton de poste : il ne vaut que pour les routes `station`, et jamais à la place d'une session ailleurs
            user = station(token) if station is not None else None
            if user is None:
                raise HTTPException(401, "invalid_station_token")
            request.state.user, request.state.session_id, request.state.station = user, None, True
            return
        stages = {"totp": (TOTP,), "enroll": (ENROLL,), "leaving": STAGES}.get(level, (FULL,))
        user = require_session(auth, settings, request, pattern, stages=stages)
        if level in ("totp", "enroll"):
            return
        if not authorize(user.profile.value, method, pattern):
            raise HTTPException(403, "forbidden")

    return check


class Login(BaseModel):
    username: str = Field(max_length=200)
    password: str = Field(max_length=1000)


class PasswordChange(BaseModel):
    current_password: str | None = Field(default=None, max_length=1000)
    new_password: str = Field(max_length=1000)


class Forgot(BaseModel):
    email: str = Field(max_length=254)


class Link(BaseModel):
    token: str = Field(max_length=200)


class LinkPassword(Link):
    password: str = Field(max_length=1000)


class Confirmation(BaseModel):
    password: str = Field(max_length=1000)


class NewUser(BaseModel):
    username: str = Field(max_length=200)
    name: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, max_length=254)
    profile: str = "reader"
    password: str | None = Field(default=None, max_length=1000)  # celui du propriétaire qui agit


class UserPatch(BaseModel):
    username: str | None = Field(default=None, max_length=200)
    name: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, max_length=254)  # "" efface l'adresse
    profile: str | None = None
    password: str | None = Field(default=None, max_length=1000)  # celui du propriétaire qui agit


def current(request: Request) -> User:
    return request.state.user


CurrentUser = Annotated[User, Depends(current)]


def set_session_cookie(
    auth: SessionService, settings: Settings, request: Request, response: Response, token: str, cookie: str = COOKIE
) -> None:
    ends = auth.session_ends(token)
    response.set_cookie(
        cookie,
        token,
        httponly=True,
        samesite="strict",
        secure=cookie_secure(request, settings),
        path="/",
        expires=ends.replace(tzinfo=UTC) if ends else None,  # date UTC avec fuseau, exigée par Starlette
    )


def recognise_browser(
    accounts: Accounts, settings: Settings, request: Request, response: Response, user: User, *, announce: bool = True
) -> None:
    """Retient ce navigateur pour ce compte, et prévient la personne si c'est un nouveau. Ne lève jamais : une alerte ne
    doit pas empêcher une connexion."""
    try:
        token = accounts.recognise(
            user,
            request.cookies.get(BROWSER_COOKIE),
            ip=client_ip(request, settings),
            user_agent=request.headers.get("user-agent"),
            announce=announce,
        )
    except Exception:  # noqa: BLE001
        log.exception("navigateur non retenu")
        return
    response.set_cookie(
        BROWSER_COOKIE,
        token,
        httponly=True,
        samesite="strict",
        secure=cookie_secure(request, settings),
        path="/api/auth",
        max_age=BROWSER_DAYS * 86400,
    )


def create_session_router(
    auth: SessionService,
    settings: Settings,
    *,
    cookie: str = COOKIE,
    dto: Callable[[Any], dict] = user_dto,
    sign_in: Callable[[Request, Response, Any], dict] | None = None,
    passkey_origin: Callable[[], str | None] = lambda: None,
) -> APIRouter:
    """Connexion, mot de passe et sessions du compte connecté. `sign_in` : ce qui suit un mot de passe juste (étapes de
    la double authentification) ; sans lui (la console), la session s'ouvre aussitôt. `passkey_origin` : adresse où
    les clés d'accès servent, s'il y en a une."""
    router = APIRouter()

    @router.get("/api/auth/status")
    def status(request: Request):
        """Premier écran : connecté ou non, et s'il n'existe encore aucun compte (instance et propriétaire à
        créer par la console)."""
        found = auth.session_user(request.cookies.get(cookie), background=True)
        user = found[0] if found else None
        steps = {}
        if sign_in is not None:
            steps = {"step": auth.stage_of(request.cookies.get(cookie)), "passkey_origin": passkey_origin()}
        return {
            **steps,  # étape de la connexion en cours, pour survivre à un rechargement de la page
            "authenticated": user is not None,
            "user": dto(user) if user else None,
            "instance": auth.place(user) if user else None,
            "no_accounts": user is None and auth.count_accounts() == 0,
            # attribut Secure du cookie qu'une connexion recevrait ici : refusé par le navigateur en http
            "cookie_secure": cookie_secure(request, settings),
            # des e-mails peuvent partir : invitation, « mot de passe oublié »
            "mail": mail_enabled(auth.db),
            # moteur local de GalWin (homelab#509) : seul lui modifie la bibliothèque ; le serveur la consulte
            "editor": settings.editor,
            # version installée ; pas avant la connexion, la route est publique
            "version": app_version() if user else None,
        }

    @router.post("/api/auth/login")
    def login(body: Login, request: Request, response: Response):
        try:
            ip = ip_key(client_ip(request, settings))
            user = auth.authenticate(body.username, body.password, ip)
            if sign_in is not None:
                return sign_in(request, response, user)
            token, _ = auth.enter(user, ip, request.headers.get("user-agent"))
        except AuthError as e:
            raise http_error(e) from None
        set_session_cookie(auth, settings, request, response, token, cookie)
        return dto(user)

    @router.post("/api/auth/logout")
    def logout(request: Request, response: Response):
        auth.close_session(request.cookies.get(cookie))
        response.delete_cookie(cookie, path="/", secure=cookie_secure(request, settings), samesite="strict")
        return {"ok": True}

    @router.get("/api/auth/me")
    def me(user: CurrentUser):
        return dto(user)

    @router.post("/api/account/password")
    def change_password(body: PasswordChange, request: Request, user: CurrentUser):
        try:
            auth.change_password(user, body.current_password, body.new_password, request.state.session_id)
        except AuthError as e:
            raise http_error(e) from None
        return {"ok": True}

    @router.get("/api/account/sessions")
    def sessions(request: Request, user: CurrentUser):
        return [
            {
                "id": s.id,
                "created_at": s.created_at,
                "last_seen_at": s.last_seen_at,
                "expires_at": s.expires_at,
                "ip": s.ip,
                "user_agent": s.user_agent,
                "current": s.id == request.state.session_id,
            }
            for s in auth.list_sessions(user.id)
        ]

    @router.delete("/api/account/sessions/{session_id}")
    def close_session(session_id: str, request: Request, response: Response, user: CurrentUser):
        if not auth.delete_session(user.id, session_id):
            raise HTTPException(404, "session_not_found")
        if session_id == request.state.session_id:
            response.delete_cookie(cookie, path="/", secure=cookie_secure(request, settings), samesite="strict")
        return {"ok": True}

    return router


def create_recovery_router(accounts: Accounts, settings: Settings, sign_in: Callable[..., dict]) -> APIRouter:
    """« Mot de passe oublié » et liens reçus par e-mail (homelab#458), sans session : application frontale seulement.
    Le jeton d'un lien arrive dans le corps de la requête, jamais dans son adresse."""
    router = APIRouter()
    asking = FailureLimiter(free=5, base_delay=60, max_delay=3600, window=900)
    guessing = FailureLimiter(free=5, base_delay=2, max_delay=300, window=900)

    def refuse_if_blocked(limiter: FailureLimiter, ip: str) -> None:
        wait = limiter.check(ip)
        if wait > 0:
            raise HTTPException(429, "too_many_attempts", headers={"Retry-After": str(int(wait) + 1)})

    @router.post("/api/auth/forgot")
    def forgot(body: Forgot, request: Request, background: BackgroundTasks):
        """Toujours la même réponse. Le compte est cherché après l'avoir envoyée : sa durée ne dit rien non plus."""
        ip = ip_key(client_ip(request, settings))
        refuse_if_blocked(asking, ip)
        asking.fail(ip)
        background.add_task(accounts.forgot_password, body.email)
        return {"ok": True}

    def with_link(request: Request, action: Callable[[], Any]) -> Any:
        ip = ip_key(client_ip(request, settings))
        refuse_if_blocked(guessing, ip)
        try:
            return action()
        except AuthError as e:
            if e.code == "invalid_link":
                guessing.fail(ip)
            raise http_error(e) from None

    @router.post("/api/auth/link")
    def link_info(body: Link, request: Request):
        return with_link(request, lambda: accounts.link_info(body.token))

    @router.post("/api/auth/link/password")
    def use_link(body: LinkPassword, request: Request, response: Response):
        """Définit le mot de passe et connecte : la personne vient de prouver qu'elle lit l'adresse du compte. Lire ses
        e-mails ne remplace pas le second facteur : il reste demandé (homelab#419)."""
        user = with_link(request, lambda: accounts.use_link(body.token, body.password))
        # l'e-mail « mot de passe changé » suffit
        return sign_in(request, response, user, announce=False, how="lien reçu par e-mail")

    return router


ROLE_NAMES = {UserProfile.OWNER: "propriétaire", UserProfile.OPERATOR: "opérateur", UserProfile.READER: "lecteur"}


def create_router(
    auth: AuthService,
    audit: Callable[[str, str], None] = lambda by, summary: None,
    reset_two_factor: Callable[..., User] | None = None,
) -> APIRouter:
    """Gestion des comptes de l'instance (propriétaire) ; `audit(qui, quoi)` inscrit chaque changement au journal.
    `reset_two_factor` : `TwoFactor.reset`."""
    router = APIRouter()

    def confirm(acting: User, password: str | None) -> None:
        """Nommer un propriétaire, ou changer l'adresse d'un propriétaire (celle où part un lien de mot de passe) :
        mot de passe redonné si le compte qui agit a la double authentification. Sans cela, une session volée
        suffirait à la contourner, par un second propriétaire qui la réinitialise (homelab#419)."""
        if acting.totp_enabled_at is not None:
            if not password:
                raise AuthError("password_required", 403)
            auth.confirm_password(acting, password)

    @router.get("/api/users")
    def list_users():
        return [user_dto(u) for u in auth.list_users()]

    @router.post("/api/users", status_code=201)
    def create_user(body: NewUser, acting: CurrentUser):
        """Invitation par e-mail si c'est possible, sinon mot de passe temporaire à transmettre."""
        try:
            if body.profile == UserProfile.OWNER.value:
                confirm(acting, body.password)
            user, password = auth.create_user(body.username, body.name, body.profile, body.email, invite=True)
        except AuthError as e:
            raise http_error(e) from None
        how = "invité" if password is None else "créé"
        audit(acting.username, f"Compte {user.username} {how} ({ROLE_NAMES[user.profile]})")
        return {"user": user_dto(user), "temporary_password": password}

    @router.patch("/api/users/{user_id}")
    def update_user(user_id: int, body: UserPatch, acting: CurrentUser):
        try:
            before = auth.get_user(user_id)
            if before.profile is UserProfile.OWNER:
                sensitive = body.email is not None and body.email.strip().lower() != (before.email or "")
            else:
                sensitive = body.profile == UserProfile.OWNER.value
            if sensitive:
                confirm(acting, body.password)
            user = auth.update_user(
                user_id, name=body.name, username=body.username, profile=body.profile, email=body.email, acting=acting
            )
        except AuthError as e:
            raise http_error(e) from None
        role = f", rôle : {ROLE_NAMES[user.profile]}" if user.profile is not before.profile else ""
        audit(acting.username, f"Compte {user.username} modifié{role}")
        return user_dto(user)

    @router.delete("/api/users/{user_id}")
    def delete_user(user_id: int, acting: CurrentUser):
        try:
            user = auth.get_user(user_id)
            auth.delete_user(user_id, acting=acting)
        except AuthError as e:
            raise http_error(e) from None
        audit(acting.username, f"Compte {user.username} supprimé")
        return {"ok": True}

    @router.post("/api/users/{user_id}/send-link")
    def send_link(user_id: int, acting: CurrentUser):
        """Lien pour choisir un mot de passe, ou nouvelle invitation ; le mot de passe actuel reste valable."""
        try:
            user = auth.send_link(user_id)
        except AuthError as e:
            raise http_error(e) from None
        audit(acting.username, f"Lien de connexion envoyé à {user.username}")
        return user_dto(user)

    @router.post("/api/users/{user_id}/reset-2fa")
    def reset_2fa(user_id: int, body: Confirmation, acting: CurrentUser):
        """Téléphone perdu : retire la double authentification d'un autre compte, mot de passe du propriétaire
        redonné."""
        user = reset_two_factor(user_id, acting=acting, password=body.password)
        audit(acting.username, f"Double authentification de {user.username} réinitialisée")
        return user_dto(user)

    return router
