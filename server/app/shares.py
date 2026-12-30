"""Partages (homelab#426, #427) : des dossiers et / ou des tags ouverts en lecture seule à des comptes nommés et, en
option, à qui connaît un lien secret.

- `/api/shares/*` (propriétaire, ou son PC GalWin avec le jeton du poste, homelab#519) : créer, modifier, lister avec
  statut, révoquer, lien secret ;
- `/api/shares/choices` : ce que l'on peut partager (dossiers, tags) et avec qui ; les numéros sont ceux d'ici, un
  dossier se reconnaît d'une base à l'autre par son identité (`uid`, `.galadriel.json`) ;
- `/api/shares/mine` : les partages ouverts au compte connecté, toutes instances confondues (homelab#461) ;
- `/api/shares/recipient` : trouve un destinataire par son adresse e-mail exacte, dans n'importe quelle instance ;
- `/api/shared/open` : ouvre un lien secret (jeton et mot de passe dans le **corps** de la requête, jamais dans une
  adresse : le lien est `/#/partage/<jeton>`, la partie après `#` n'est jamais envoyée au serveur ni journalisée) ;
- `/api/shared/{id}/*` : la consultation (`library.api` en lecture seule) limitée au périmètre du partage.

Accès à un partage = propriétaire de l'instance (aperçu), ou compte nommé du partage (de cette instance ou d'une
autre : le partage est le seul pont entre instances, homelab#461), ou cookie d'un lien secret encore valable. Le
propriétaire d'une autre instance peut en plus copier des photos dans sa boîte d'arrivée si le partage autorise le
téléchargement (`library.api`, `/api/shared/{id}/import`).
Un partage désactivé, expiré ou supprimé coupe tout de suite : les contrôles se font à chaque requête.
Le lien s'ouvre par l'empreinte de son jeton. Le jeton est aussi gardé en clair, pour être réaffiché au propriétaire
(homelab#520) : il ne sort que par `GET /api/shares/{id}/secret`, jamais dans la liste, les journaux ni l'audit, et
s'efface avec le lien.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from . import server_settings
from .audit import record
from .auth.api import client_ip, cookie_secure
from .auth.limits import FailureLimiter, ip_key
from .auth.passwords import hash_password, random_token, verify_password
from .auth.service import AuthService
from .config import Settings
from .db import Database
from .db.core import User, UserProfile
from .db.models import (
    Folder,
    Photo,
    PhotoTag,
    Share,
    ShareGrant,
    ShareScope,
    ShareUser,
    Tag,
)
from .library.api import folder_counts
from .library.scope import Scope
from .mail.queue import already_told, enqueue, mail_enabled
from .mail.templates import SHARE

log = logging.getLogger("galadriel.shares")

GRANT_HOURS = 12  # durée d'une ouverture par lien secret (cookie), sauf fin de validité plus proche
TOUCH_EVERY = timedelta(hours=1)  # « dernier accès » et audit d'un accès nommé : au plus une fois par heure


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _sha256(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def cookie_name(uid: str) -> str:
    return f"galadriel_share_{uid}"


def share_of(s, uid: str) -> Share | None:
    """Le partage de cet identifiant public (`Share.uid`) ; l'identifiant interne ne sort jamais de l'API."""
    return s.scalar(select(Share).where(Share.uid == uid))


def status_of(share: Share, now: datetime) -> str:
    if not share.active:
        return "disabled"
    if share.expires_at is not None and share.expires_at <= now:
        return "expired"
    return "active"


def _end_of_day(day: date | None) -> datetime | None:
    """Fin de validité (exclusive) d'un partage qui expire « le » jour donné : la fin de ce jour à l'heure locale
    du serveur (`TZ`), rendue en UTC naïf comme les autres dates de la base."""
    if not day:
        return None
    midnight = datetime(day.year, day.month, day.day) + timedelta(days=1)
    return midnight.astimezone(UTC).replace(tzinfo=None)


def _parse_day(value: str | None, what: str) -> date | None:
    if value is None or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise HTTPException(422, f"{what} : date au format AAAA-MM-JJ") from None


def _on(expires: datetime | None) -> str | None:
    if not expires:
        return None
    return (expires.replace(tzinfo=UTC).astimezone() - timedelta(days=1)).date().isoformat()


class SecretBody(BaseModel):
    password: str | None = Field(default=None, max_length=200)
    expires_on: str | None = None


class ShareBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    folders: list[int] = Field(default=[], max_length=500)
    tags: list[int] = Field(default=[], max_length=500)
    users: list[int] = Field(default=[], max_length=500)
    expires_on: str | None = None
    active: bool = True
    allow_download: bool = False
    hide_gps: bool = False
    show_people: bool = False
    secret: SecretBody | None = None  # création seulement ; ensuite POST /api/shares/{id}/secret


class SharePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    folders: list[int] | None = Field(default=None, max_length=500)
    tags: list[int] | None = Field(default=None, max_length=500)
    users: list[int] | None = Field(default=None, max_length=500)
    expires_on: str | None = None
    active: bool | None = None
    allow_download: bool | None = None
    hide_gps: bool | None = None
    show_people: bool | None = None


class PreviewBody(BaseModel):
    folders: list[int] = Field(default=[], max_length=500)
    tags: list[int] = Field(default=[], max_length=500)


class RecipientBody(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class OpenBody(BaseModel):
    token: str = Field(max_length=300)
    password: str | None = Field(default=None, max_length=200)


def _scope(share: Share) -> Scope:
    return Scope(
        restricted=True,
        folder_ids=tuple(sorted(r.folder_id for r in share.scope if r.folder_id is not None)),
        tag_ids=tuple(sorted(r.tag_id for r in share.scope if r.tag_id is not None)),
        hide_gps=share.hide_gps,
        hide_people=not share.show_people,
        allow_download=share.allow_download,
    )


class Shares:
    def __init__(self, db: Database, auth: AuthService, settings: Settings, bridge=None):
        self.db = db
        self.auth = auth  # comptes de l'instance ; `auth.recipients` : destinataires de toutes les instances
        self.settings = settings
        # `hub.Bridge` : partages reçus de toutes les instances, copie vers une autre boîte d'arrivée (homelab#461)
        self.bridge = bridge

    def owns(self, user: User | None) -> bool:
        """Propriétaire de **cette** instance : le propriétaire d'une autre instance n'est qu'un destinataire."""
        return user is not None and user.profile is UserProfile.OWNER and user.instance_id == self.auth.instance

    def received_by(self, user: User) -> list[dict]:
        """Les partages de cette instance ouverts à ce compte (actifs, non expirés)."""
        now = utcnow()
        out = []
        with self.db.session() as s:
            q = select(Share).join(ShareUser, ShareUser.share_id == Share.id).where(ShareUser.user_id == user.id)
            for x in s.scalars(q.order_by(Share.name)):
                if status_of(x, now) != "active":
                    continue
                scope = _scope(x)
                photos = s.scalar(select(func.count()).select_from(Photo).where(*scope.where(s))) or 0
                cover = s.scalar(select(Photo.uid).where(*scope.where(s)).order_by(Photo.uid).limit(1))
                out.append({**self.public_info(x), "photos": photos, "cover": cover, "by": x.created_by})
        return out

    def exists(self, uid: str) -> bool:
        with self.db.session() as s:
            return share_of(s, uid) is not None

    def has_link(self, digest: str) -> bool:
        """Un partage de cette instance porte ce lien secret (empreinte du jeton)."""
        with self.db.session() as s:
            return s.scalar(select(Share.id).where(Share.secret_hash == digest)) is not None

    def tell(self, share_uid: str, name: str, people: set[int], by: User | None) -> None:
        """Prévient par e-mail ceux qui ne l'ont pas encore été pour ce partage (homelab#458). Un compte invité qui ne
        s'est pas activé ne l'est pas : il trouvera le partage en arrivant. Ne lève jamais."""
        try:
            users = [u for u, _ in self.auth.recipients(people) if u.password_hash]
            with self.auth.db.session() as s:
                told = already_told(s, SHARE, share_uid, {u.id for u in users})
                for user in users:
                    if user.id not in told:
                        params = {"name": name, "share": share_uid, "by": (by.name or by.username) if by else None}
                        enqueue(s, SHARE, user, params, ref=share_uid)
        except Exception:  # noqa: BLE001
            log.exception("partage %s : destinataires non prévenus", share_uid)

    # --- accès ----------------------------------------------------------------------------------------------------
    def guard(self, request: Request, share_id: str) -> None:
        """Dépendance des routes `/api/shared/{share_id}/*` : vérifie l'accès et pose le périmètre de la requête."""
        now = utcnow()
        user: User | None = getattr(request.state, "user", None)
        owner = self.owns(user)
        audit: tuple[str, str, int] | None = None
        with self.db.session() as s:
            share = share_of(s, share_id)
            if share is None:
                raise HTTPException(404, "partage introuvable")
            if not owner:
                if status_of(share, now) != "active":
                    raise HTTPException(404, "partage introuvable")
                allowed = user is not None and s.get(ShareUser, (share.id, user.id)) is not None
                via_link = False
                if not allowed:
                    via_link = self._grant_ok(s, share, request.cookies.get(cookie_name(share.uid)), now)
                if not (allowed or via_link):
                    raise HTTPException(
                        404 if user is not None else 401, "partage introuvable" if user else "unauthorized"
                    )
                if share.last_access_at is None or now - share.last_access_at >= TOUCH_EVERY:
                    audit = self._touch(share, now, user.username if allowed and user else None)
            request.state.scope = _scope(share)
            request.state.share = {"id": share.uid, "name": share.name, "owner_preview": owner}
        if audit:  # hors de la session : l'audit écrit dans sa propre transaction
            record(self.db, audit[0], "access", audit[1], audit[2])

    @staticmethod
    def _touch(share: Share, now: datetime, username: str | None) -> tuple[str, str, int]:
        """Date du dernier accès et nombre d'accès ; rend de quoi l'inscrire à l'audit une fois la session fermée."""
        share.last_access_at = now
        share.access_count = (share.access_count or 0) + 1
        return username or "(lien secret)", f"Accès au partage « {share.name} »", share.id

    @staticmethod
    def _grant_ok(s, share: Share, token: str | None, now: datetime) -> bool:
        if not token or share.secret_hash is None:
            return False
        if share.secret_expires_at is not None and share.secret_expires_at <= now:
            return False
        grant = s.get(ShareGrant, _sha256(token))
        return grant is not None and grant.share_id == share.id and grant.expires_at > now

    def open_link(self, request: Request, response: Response, body: OpenBody) -> dict:
        """Ouvre un lien secret : cookie d'accès au partage, renvoie ce qu'il faut pour afficher la galerie. Lien
        inconnu, éteint ou mot de passe faux : 403 `invalid_link` (compté par `create_link_router`)."""
        now = utcnow()
        digest = _sha256(body.token.strip())
        with self.db.session() as s:
            share = s.scalar(select(Share).where(Share.secret_hash == digest))
            # comparaison à temps constant de l'empreinte trouvée (défense en profondeur)
            if share is None or not hmac.compare_digest(share.secret_hash or "", digest):
                raise HTTPException(403, "invalid_link")
            if status_of(share, now) != "active" or (share.secret_expires_at and share.secret_expires_at <= now):
                raise HTTPException(403, "invalid_link")
            if share.secret_password_hash:
                if not body.password:
                    raise HTTPException(401, "password_required")
                if not verify_password(body.password, share.secret_password_hash):
                    raise HTTPException(403, "invalid_link")
            token = random_token()
            ends = now + timedelta(hours=GRANT_HOURS)
            if share.secret_expires_at is not None:
                ends = min(ends, share.secret_expires_at)
            if share.expires_at is not None:
                ends = min(ends, share.expires_at)
            s.add(ShareGrant(id=_sha256(token), share_id=share.id, created_at=now, expires_at=ends))
            for old in s.scalars(select(ShareGrant).where(ShareGrant.expires_at <= now)):
                s.delete(old)  # ménage des ouvertures périmées
            audit = self._touch(share, now, None)
            out = self.public_info(share)
            uid = share.uid
        record(self.db, audit[0], "access", audit[1], audit[2])
        response.set_cookie(
            cookie_name(uid),
            token,
            httponly=True,
            samesite="strict",
            secure=cookie_secure(request, self.settings),
            path=f"/api/shared/{uid}",
            expires=ends.replace(tzinfo=UTC),
        )
        return out

    @staticmethod
    def public_info(share: Share) -> dict:
        """Ce que voit la personne qui reçoit le partage (jamais le créateur du lien, ni le périmètre exact)."""
        return {
            "id": share.uid,
            "name": share.name,
            "description": share.description,
            "allow_download": share.allow_download,
            "hide_gps": share.hide_gps,
            "show_people": share.show_people,
            "expires_on": _on(share.expires_at),
        }

    # --- description pour le propriétaire --------------------------------------------------------------------------
    def describe(self, s, share: Share, now: datetime) -> dict:
        scope = _scope(share)
        cond = scope.where(s)
        photos = s.scalar(select(func.count()).select_from(Photo).where(*cond)) or 0
        folders = []
        for f in s.scalars(select(Folder).where(Folder.id.in_(scope.folder_ids)).order_by(Folder.rel_path)):
            n = s.scalar(select(func.count()).select_from(Photo).where(*Scope(True, (f.id,)).where(s))) or 0
            folders.append({"id": f.id, "rel_path": f.rel_path, "name": f.name or "Bibliothèque", "count": n})
        tags = []
        for t in s.scalars(select(Tag).where(Tag.id.in_(scope.tag_ids)).order_by(Tag.category, Tag.name)):
            n = s.scalar(select(func.count()).select_from(PhotoTag).where(PhotoTag.tag_id == t.id)) or 0
            tags.append({"id": t.id, "name": t.name, "category": t.category.value, "count": n})
        ids = set(s.scalars(select(ShareUser.user_id).where(ShareUser.share_id == share.id)))
        people = [
            {
                "id": u.id,
                "username": u.username,
                "name": u.name,
                # nom de l'instance du destinataire s'il n'est pas d'ici
                "instance": place if u.instance_id != self.auth.instance else None,
            }
            for u, place in self.auth.recipients(ids)
        ]
        return {
            "id": share.uid,
            "name": share.name,
            "description": share.description,
            "created_by": share.created_by,
            "created_at": share.created_at.isoformat(),
            "status": status_of(share, now),
            "active": share.active,
            "expires_on": _on(share.expires_at),
            "allow_download": share.allow_download,
            "hide_gps": share.hide_gps,
            "show_people": share.show_people,
            "photos": photos,
            "folders": folders,
            "tags": tags,
            "people": people,
            "secret": {
                "enabled": share.secret_hash is not None,
                "readable": share.secret_token is not None,  # faux : lien créé avant homelab#520, pas réaffichable
                "password": share.secret_password_hash is not None,
                "expires_on": _on(share.secret_expires_at),
            },
            "last_access_at": share.last_access_at.isoformat() if share.last_access_at else None,
            "access_count": share.access_count or 0,
        }


def create_link_router(candidates: Callable[[], list[Shares]], settings: Settings) -> APIRouter:
    """Ouverture d'un lien secret (`/api/shared/open`), dans l'application frontale : un jeton ne dit pas de quelle
    instance il vient, on le cherche dans chacune (homelab#459). Échecs limités par adresse, comme la connexion, avec
    un seul compteur pour tout le serveur."""
    r = APIRouter(tags=["partages"])
    limiter = FailureLimiter(free=5, base_delay=2.0, max_delay=300.0, window=900.0)

    @r.post("/api/shared/open")
    def open_link(body: OpenBody, request: Request, response: Response):
        ip = ip_key(client_ip(request, settings))
        wait = limiter.check(ip)
        if wait > 0:
            raise HTTPException(429, "too_many_attempts", headers={"Retry-After": str(int(wait) + 1)})
        digest = _sha256(body.token.strip())
        owner = next((shares for shares in candidates() if shares.has_link(digest)), None)
        try:
            if owner is None:
                raise HTTPException(403, "invalid_link")
            out = owner.open_link(request, response, body)
        except HTTPException as e:
            if e.status_code == 403:  # 401 : il manque seulement le mot de passe, ce n'est pas un échec
                limiter.fail(ip)
            raise
        limiter.reset(ip)
        return out

    return r


def create_router(shares: Shares) -> tuple[APIRouter, APIRouter]:
    """Deux routeurs de l'instance : gestion (`/api/shares`, propriétaire) et ce que voit le destinataire
    (`/api/shared/{id}/info`, protégé par `shares.guard`)."""
    db = shares.db
    manage = APIRouter(tags=["partages"])
    shared = APIRouter(tags=["partages"])

    def actor(request: Request) -> str | None:
        user = getattr(request.state, "user", None)
        return user.username if user else None

    def load(s, share_id: str) -> Share:
        share = share_of(s, share_id)
        if share is None:
            raise HTTPException(404, "partage introuvable")
        return share

    def check_ids(s, body_folders: list[int], body_tags: list[int], body_users: list[int]) -> None:
        folders, tags, users = sorted(set(body_folders)), sorted(set(body_tags)), sorted(set(body_users))
        if set(s.scalars(select(Folder.id).where(Folder.id.in_(folders)))) != set(folders):
            raise HTTPException(422, "dossier inconnu")
        if set(s.scalars(select(Tag.id).where(Tag.id.in_(tags)))) != set(tags):
            raise HTTPException(422, "tag inconnu")
        ok = {u.id for u, _ in shares.auth.recipients(users) if not shares.owns(u)}
        if ok != set(users):
            raise HTTPException(422, "destinataire inconnu (le propriétaire de l'instance voit déjà tout)")

    def link(token: str | None) -> dict:
        """Le jeton d'un lien, et l'adresse publique du serveur où l'ouvrir (console, écran Réglages) ; None si elle
        n'est pas réglée : celle par laquelle on est venu. Le lien est `<adresse>/#/partage/<jeton>`."""
        return {"link_token": token, "public_url": server_settings.read(shares.auth.db).public_url or None}

    def set_scope(share: Share, folders: list[int], tags: list[int], users: list[int]) -> None:
        if not folders and not tags:
            raise HTTPException(422, "un partage ouvre au moins un dossier ou un tag")
        share.scope = [ShareScope(folder_id=f) for f in sorted(set(folders))] + [
            ShareScope(tag_id=t) for t in sorted(set(tags))
        ]
        share.people = [ShareUser(user_id=u) for u in sorted(set(users))]

    def new_secret(share: Share, body: SecretBody) -> str:
        if body.password is not None and body.password != "" and len(body.password) < 6:
            raise HTTPException(422, "mot de passe du lien : 6 caractères au moins")
        token = random_token(32)
        share.secret_hash, share.secret_token = _sha256(token), token
        share.secret_password_hash = hash_password(body.password) if body.password else None
        share.secret_expires_at = _end_of_day(_parse_day(body.expires_on, "expiration du lien"))
        return token

    @manage.get("/api/shares")
    def list_shares():
        now = utcnow()
        with db.session() as s:
            rows = list(s.scalars(select(Share).order_by(Share.created_at.desc(), Share.id.desc())))
            return [shares.describe(s, x, now) for x in rows]

    @manage.get("/api/shares/mine")
    def mine(request: Request):
        """« Partagés avec moi » : les partages ouverts à ce compte (actifs, non expirés), de cette instance et des
        autres. `instance` : nom de l'instance d'origine si ce n'est pas celle du compte."""
        user = request.state.user
        if shares.bridge is not None:
            return shares.bridge.received(user)
        return [{**x, "instance": None} for x in shares.received_by(user)]

    @manage.get("/api/shares/choices")
    def choices():
        """Ce que l'on peut mettre dans un partage, avec les numéros d'ici : dossiers et tags qui ont des photos, et
        comptes de l'instance (sans leur adresse) ; `mail` : les destinataires seront prévenus."""
        with db.session() as s:
            rows, _, total, _ = folder_counts(s)
            folders = [
                {"id": f.id, "uid": f.uid, "rel_path": f.rel_path, "name": f.name, "total": total[f.id]}
                for f in sorted(rows, key=lambda f: f.rel_path)
                if total[f.id]
            ]
            n = func.count(PhotoTag.photo_id)
            used = select(Tag, n).join(PhotoTag, PhotoTag.tag_id == Tag.id).group_by(Tag.id)
            tags = [
                {"id": t.id, "name": t.name, "category": t.category.value, "count": c}
                for t, c in s.execute(used.order_by(Tag.category, Tag.name))
            ]
        people = [
            {"id": u.id, "username": u.username, "name": u.name} for u in shares.auth.list_users() if not shares.owns(u)
        ]
        return {"folders": folders, "tags": tags, "people": people, "mail": mail_enabled(shares.auth.db)}

    # Recherche d'un destinataire par adresse : limitée, sans quoi elle dirait qui a un compte sur le serveur.
    lookups = FailureLimiter(free=20, base_delay=60.0, max_delay=3600.0, window=3600.0)

    @manage.post("/api/shares/recipient")
    def recipient(body: RecipientBody, request: Request):
        """Le compte de cette adresse exacte, dans n'importe quelle instance ; 404 si personne ne l'a (il reste le
        lien secret). Jamais une recherche partielle."""
        key = f"user:{request.state.user.id}"
        wait = lookups.check(key)
        if wait > 0:
            raise HTTPException(429, "too_many_attempts", headers={"Retry-After": str(int(wait) + 1)})
        found = shares.auth.recipient(body.email)
        if found is None:
            lookups.fail(key)
            raise HTTPException(404, "unknown_recipient")
        user, place = found
        if shares.owns(user):
            raise HTTPException(409, "owner_sees_all")
        here = user.instance_id == shares.auth.instance
        return {"id": user.id, "username": user.username, "name": user.name, "instance": None if here else place}

    @manage.post("/api/shares/preview")
    def preview(body: PreviewBody):
        """Ce qu'ouvrirait ce périmètre : nombre de photos, couvertures, lieux et coordonnées, sans date."""
        scope = Scope(
            restricted=True, folder_ids=tuple(sorted(set(body.folders))), tag_ids=tuple(sorted(set(body.tags)))
        )
        with db.session() as s:
            check_ids(s, body.folders, body.tags, [])
            cond = scope.where(s)
            n = lambda *extra: s.scalar(select(func.count()).select_from(Photo).where(*cond, *extra)) or 0  # noqa: E731
            lo, hi = s.execute(select(func.min(Photo.year), func.max(Photo.year)).where(*cond)).one()
            covers = list(s.scalars(select(Photo.uid).where(*cond).order_by(Photo.uid).limit(6)))
            return {
                "photos": n(),
                "cover": covers,
                "first_year": lo,
                "last_year": hi,
                "with_place": n(Photo.place.is_not(None)),
                "with_gps": n(Photo.lat.is_not(None)),
                "undated": n(Photo.year.is_(None)),
            }

    @manage.post("/api/shares", status_code=201)
    def create(body: ShareBody, request: Request):
        now = utcnow()
        with db.session() as s:
            check_ids(s, body.folders, body.tags, body.users)
            share = Share(
                name=" ".join(body.name.split()),
                description=(body.description or "").strip() or None,
                created_by=actor(request),
                created_at=now,
                expires_at=_end_of_day(_parse_day(body.expires_on, "expiration")),
                active=body.active,
                allow_download=body.allow_download,
                hide_gps=body.hide_gps,
                show_people=body.show_people,
            )
            set_scope(share, body.folders, body.tags, body.users)
            token = new_secret(share, body.secret) if body.secret is not None else None
            s.add(share)
            s.flush()
            out, row_id = shares.describe(s, share, now), share.id
        if out["status"] == "active":
            shares.tell(out["id"], out["name"], set(body.users), getattr(request.state, "user", None))
        record(db, actor(request), "share", f"Partage créé : « {out['name']} » ({out['photos']} photos)", row_id)
        return {**out, **link(token)}  # ensuite, le jeton se relit par `GET /api/shares/{id}/secret`

    @manage.get("/api/shares/{share_id}")
    def get_share(share_id: str):
        with db.session() as s:
            return shares.describe(s, load(s, share_id), utcnow())

    @manage.patch("/api/shares/{share_id}")
    def update(share_id: str, body: SharePatch, request: Request):
        now = utcnow()
        given = body.model_fields_set
        with db.session() as s:
            share = load(s, share_id)
            was_open = status_of(share, now) == "active"
            before = {u.user_id for u in share.people}
            if "name" in given and body.name:
                share.name = " ".join(body.name.split())
            if "description" in given:
                share.description = (body.description or "").strip() or None
            if "expires_on" in given:
                share.expires_at = _end_of_day(_parse_day(body.expires_on, "expiration"))
            for field in ("active", "allow_download", "hide_gps", "show_people"):
                if field in given and getattr(body, field) is not None:
                    setattr(share, field, getattr(body, field))
            if given & {"folders", "tags", "users"}:
                folders = (
                    body.folders
                    if "folders" in given and body.folders is not None
                    else [r.folder_id for r in share.scope if r.folder_id is not None]
                )
                tags = (
                    body.tags
                    if "tags" in given and body.tags is not None
                    else [r.tag_id for r in share.scope if r.tag_id is not None]
                )
                users = body.users if "users" in given and body.users is not None else [u.user_id for u in share.people]
                check_ids(s, folders, tags, users)
                set_scope(share, folders, tags, users)
            s.flush()
            out, row_id = shares.describe(s, share, now), share.id
            people = {u.user_id for u in share.people}
        if out["status"] == "active":  # ajoutés, ou tous si le partage s'ouvre seulement maintenant
            new = people - before if was_open else people
            shares.tell(out["id"], out["name"], new, getattr(request.state, "user", None))
        what = ", ".join(sorted(given)) or "rien"
        record(db, actor(request), "share", f"Partage modifié : « {out['name']} » ({what})", row_id)
        return out

    @manage.delete("/api/shares/{share_id}")
    def revoke(share_id: str, request: Request):
        """Révocation : le partage disparaît, avec ses accès, son lien et les ouvertures en cours. Immédiat."""
        with db.session() as s:
            share = load(s, share_id)
            name, row_id = share.name, share.id
            s.delete(share)
        record(db, actor(request), "share", f"Partage révoqué : « {name} »", row_id)
        return {"ok": True}

    @manage.get("/api/shares/{share_id}/secret")
    def read_secret(share_id: str, response: Response):
        """Le jeton du lien en cours, sans le changer (homelab#520) : seule route qui le relit. 404 `no_link` sans lien,
        410 `link_not_kept` pour un lien créé avant : seule son empreinte est gardée. Jamais le mot de passe."""
        with db.session() as s:
            share = load(s, share_id)
            enabled, token = share.secret_hash is not None, share.secret_token
        if not enabled:
            raise HTTPException(404, "no_link")
        if token is None:
            raise HTTPException(410, "link_not_kept")
        response.headers["Cache-Control"] = "no-store"
        return link(token)

    @manage.post("/api/shares/{share_id}/secret")
    def rotate_secret(share_id: str, body: SecretBody, request: Request):
        """(Re)crée le lien secret : l'ancien cesse de marcher et les ouvertures en cours se ferment."""
        with db.session() as s:
            share = load(s, share_id)
            token = new_secret(share, body)
            for g in s.scalars(select(ShareGrant).where(ShareGrant.share_id == share.id)):
                s.delete(g)
            s.flush()
            name, row_id, secret = share.name, share.id, shares.describe(s, share, utcnow())["secret"]
        record(db, actor(request), "share", f"Lien secret créé pour « {name} »", row_id)
        return {**link(token), "secret": secret}

    @manage.delete("/api/shares/{share_id}/secret")
    def drop_secret(share_id: str, request: Request):
        with db.session() as s:
            share = load(s, share_id)
            share.secret_hash = share.secret_token = share.secret_password_hash = share.secret_expires_at = None
            for g in s.scalars(select(ShareGrant).where(ShareGrant.share_id == share.id)):
                s.delete(g)
            name, row_id = share.name, share.id
        record(db, actor(request), "share", f"Lien secret supprimé pour « {name} »", row_id)
        return {"ok": True}

    @shared.get("/api/shared/{share_id}/info")
    def info(share_id: str, request: Request):
        with db.session() as s:
            share = load(s, share_id)
            out = shares.public_info(share)
        out["owner_preview"] = request.state.share["owner_preview"]
        # Le propriétaire d'une autre instance peut copier des photos dans sa boîte d'arrivée (homelab#461) ; la route
        # d'import le vérifie de nouveau.
        user = getattr(request.state, "user", None)
        out["can_copy"] = bool(
            out["allow_download"]
            and not out["owner_preview"]
            and user is not None
            and user.profile is UserProfile.OWNER
            and shares.bridge is not None
        )
        return out

    return manage, shared
