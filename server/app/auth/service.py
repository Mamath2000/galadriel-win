"""Comptes, dans la base commune : `Accounts` (tout le serveur, connexion et sessions) et `AuthService` (ceux d'une
instance et leur gestion, repris de homelab-manager : `auth.ts`). Mots de passe et sessions : `sessions.py`.

`AuthService` est lié à une instance : il ne voit, ne crée et ne reconnaît une session que pour ses comptes. Un compte
d'une autre instance y est refusé comme un compte inconnu.
Le premier compte d'une instance (son propriétaire) est créé par la console, pas ici.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from ..db import Database
from ..db.core import AuthSession, InstanceRecord, KnownBrowser, User, UserProfile, WebauthnChallenge
from ..mail import links
from ..mail.queue import enqueue
from ..mail.templates import INVITE, NEW_LOGIN, PASSWORD_CHANGED, RESET, browser_name, when_text
from . import devices
from .limits import FailureLimiter
from .passwords import hash_password, password_problem, random_token, temporary_password
from .sessions import ENROLL, FULL, TOTP, AuthError, SessionService, _sha256, utcnow

__all__ = ["Accounts", "AuthError", "AuthService", "utcnow"]

FACTOR_RECENT = timedelta(minutes=10)
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]+$")


def clean_email(email: str | None) -> str | None:
    value = (email or "").strip().lower()
    if not value:
        return None
    if len(value) > 254 or not _EMAIL.match(value):
        raise AuthError("invalid_email", 422)
    return value


class Accounts(SessionService):
    """Les comptes de toutes les instances, pour la connexion, les sessions et les liens reçus par e-mail seulement
    (application frontale, homelab#459) : un identifiant est unique sur le serveur, il suffit à trouver l'instance."""

    Account = User
    Session = AuthSession

    def __init__(
        self,
        db: Database,
        *,
        local: bool = False,
        journal: Callable[[User, str, bool], None] | None = None,
        **options,
    ):
        """`local` : moteur local de GalWin, qui se connecte tout seul ; la double authentification n'y existe pas.
        `journal(compte, texte, plus_tard)` : inscrit au journal de l'instance du compte."""
        super().__init__(db, **options)
        self.local, self._journal = local, journal
        # « Mot de passe oublié » : 3 demandes par adresse e-mail, puis une par heure au plus. En silence : le dire
        # révélerait que l'adresse est connue.
        self._asked = FailureLimiter(free=3, base_delay=3600, max_delay=3600, window=3600)

    @staticmethod
    def _disabled(s, instance_id: str) -> bool:
        record = s.get(InstanceRecord, instance_id)
        return record is not None and record.disabled_at is not None

    def _check_open(self, user: User) -> None:
        with self.db.session() as s:
            if self._disabled(s, user.instance_id):
                raise AuthError("instance_disabled", 403)

    def journal(self, user: User, summary: str, *, later: bool = False) -> None:
        if self._journal is not None and not self.local:
            self._journal(user, summary, later)

    def _next_stage(self, user: User, *, factor: bool, trusted: str | None) -> str:
        if self.local:
            return FULL
        with self.db.session() as s:  # relu : la 2FA a pu être activée depuis
            enrolled = s.scalar(select(User.totp_enabled_at).where(User.id == user.id)) is not None
            instance = s.get(InstanceRecord, user.instance_id)
            if enrolled:
                days = instance.trusted_days if instance else 0
                return FULL if factor or devices.recognise(s, user.id, trusted, days, self.now()) else TOTP
            return ENROLL if instance is not None and instance.require_2fa else FULL

    def factor_is_recent(self, user: User, session_id: str | None) -> bool:
        """Un second facteur a-t-il été validé dans cette session il y a moins de 10 minutes ?"""
        with self.db.session() as s:
            row = s.get(AuthSession, session_id) if session_id else None
            return (
                row is not None
                and row.user_id == user.id
                and row.stage == FULL
                and row.factor_at is not None
                and self.now() - row.factor_at < FACTOR_RECENT
            )

    def _password_set(self, s, user: User, *, announce: bool) -> None:
        """Par tous les chemins : les liens reçus et les appareils de confiance ne valent plus (homelab#419)."""
        links.revoke(s, user.id)
        devices.forget(s, user.id)
        s.execute(delete(WebauthnChallenge).where(WebauthnChallenge.user_id == user.id))  # clé en cours d'ajout
        if user.totp_enabled_at is None:
            user.totp_secret = None  # activation commencée avec l'ancien mot de passe
        if announce:
            enqueue(s, PASSWORD_CHANGED, user, {"when": when_text()})

    def place(self, user: User) -> str | None:
        """Nom affiché de l'instance du compte."""
        with self.db.session() as s:
            return s.scalar(select(InstanceRecord.name).where(InstanceRecord.id == user.instance_id))

    # --- destinataires d'un partage (homelab#461) : le partage est le seul pont entre instances ------------------

    def recipients(self, ids: list[int] | set[int]) -> list[tuple[User, str]]:
        """Les comptes parmi `ids`, de toutes les instances, avec le nom de leur instance (les autres sont ignorés).
        Sans `_scope` : un partage peut s'ouvrir à quelqu'un d'une autre instance."""
        if not ids:
            return []
        with self.db.session() as s:
            rows = s.execute(
                select(User, InstanceRecord.name)
                .join(InstanceRecord, InstanceRecord.id == User.instance_id)
                .where(User.id.in_(sorted(ids)))
                .order_by(User.id)
            )
            return [(user, name) for user, name in rows]

    def recipient(self, email: str) -> tuple[User, str] | None:
        """Le compte de cette adresse exacte, quelle que soit son instance, ou None."""
        address = (email or "").strip().lower()
        if not address:
            return None
        with self.db.session() as s:
            row = s.execute(
                select(User, InstanceRecord.name)
                .join(InstanceRecord, InstanceRecord.id == User.instance_id)
                .where(User.email == address)
            ).first()
            return (row[0], row[1]) if row else None

    # --- liens reçus par e-mail (homelab#458) -----------------------------------------------------------------

    def forgot_password(self, email: str) -> None:
        """Dépose un e-mail avec un lien si un compte a cette adresse (une nouvelle invitation s'il n'est pas encore
        activé). Ne dit jamais si c'est le cas."""
        address = (email or "").strip().lower()
        if not address or self._asked.check(address):
            return
        self._asked.fail(address)
        with self.db.session() as s:
            user = s.scalar(select(User).where(User.email == address))
            if user is not None and not self._disabled(s, user.instance_id):
                enqueue(s, RESET if user.password_hash else INVITE, user)

    def link_info(self, token: str) -> dict:
        """Ce que montre la page d'un lien valable ; ne le consomme pas."""
        with self.db.session() as s:
            user = links.find(s, token, self.now())
            if user is None:
                raise AuthError("invalid_link", 403)
            record = s.get(InstanceRecord, user.instance_id)
            if self._disabled(s, user.instance_id):
                raise AuthError("instance_disabled", 403)
            return {
                "activated": user.password_hash is not None,
                "username": user.username,
                "name": user.name,
                "instance": record.name if record else "",
                "profile": user.profile.value,
            }

    def use_link(self, token: str, password: str) -> User:
        """Définit le mot de passe et consomme le lien ; ferme toutes les sessions du compte. Un mot de passe refusé
        laisse le lien valable."""
        now = self.now()
        with self.db.session() as s:
            user = links.find(s, token, now)
            if user is None:
                raise AuthError("invalid_link", 403)
            if self._disabled(s, user.instance_id):
                raise AuthError("instance_disabled", 403)
            problem = password_problem(password, user.username)
            if problem:
                raise AuthError(problem, 422)
        digest = hash_password(password)  # lent : hors de toute transaction
        with self.db.session() as s:
            user = links.find(s, token, now)
            if user is None or not links.take(s, token, now):
                raise AuthError("invalid_link", 403)
            self._password_set(s, user, announce=user.password_hash is not None)
            user.password_hash, user.must_change_password = digest, False
            s.query(AuthSession).filter(AuthSession.user_id == user.id).delete()
            return user

    # --- navigateurs connus ----------------------------------------------------------------------------------

    def recognise(
        self, user: User, browser: str | None, *, ip: str, user_agent: str | None, announce: bool = True
    ) -> str:
        """Après une connexion : retient ce navigateur et prévient la personne s'il est nouveau (sauf à sa toute
        première connexion). Renvoie le jeton à garder en cookie, le même s'il y en avait déjà un."""
        token = browser if browser and len(browser) <= 100 else random_token()
        now, key = self.now(), _sha256(token)
        with self.db.session() as s:
            known = s.get(KnownBrowser, (key, user.id))
            if known is not None:
                known.last_seen_at = now
                return token
            s.add(KnownBrowser(id=key, user_id=user.id, last_seen_at=now))
            if announce and user.last_login_at is not None:
                enqueue(s, NEW_LOGIN, user, {"when": when_text(), "ip": ip, "browser": browser_name(user_agent)})
        return token


class AuthService(Accounts):
    _clean_email = staticmethod(clean_email)

    def __init__(self, db: Database, instance: str, *, forget: Callable[[int], None] | None = None, **options):
        super().__init__(db, **options)
        self.instance = instance
        # Appelé après la suppression d'un compte : nettoie ce qui le désigne dans la base de l'instance.
        self.forget = forget

    def _scope(self) -> list:
        return [User.instance_id == self.instance]

    # --- comptes -------------------------------------------------------------------------------------------

    def list_users(self) -> list[User]:
        with self.db.session() as s:
            return list(s.scalars(select(User).where(User.instance_id == self.instance).order_by(User.username)))

    def users(self, ids: list[int] | set[int]) -> list[User]:
        """Les comptes de l'instance parmi `ids` (les autres sont ignorés)."""
        if not ids:
            return []
        with self.db.session() as s:
            return list(
                s.scalars(
                    select(User).where(User.id.in_(sorted(ids)), User.instance_id == self.instance).order_by(User.id)
                )
            )

    def _check_email(self, s, email: str) -> None:
        """Une adresse = un compte = une instance : à quelqu'un d'une autre instance, on fait un partage."""
        found = s.scalar(select(User.instance_id).where(User.email == email))
        if found is not None:
            raise AuthError("email_taken" if found == self.instance else "email_elsewhere", 409)

    @staticmethod
    def _profile(profile: str) -> UserProfile:
        try:
            return UserProfile(profile)
        except ValueError:
            raise AuthError("invalid_profile", 422) from None

    def create_user(
        self, username: str, name: str | None, profile: str, email: str | None = None, *, invite: bool = False
    ) -> tuple[User, str | None]:
        """Crée un compte avec un mot de passe temporaire, affiché une seule fois, à remplacer à la connexion.

        `invite` : si l'envoi des e-mails est réglé et qu'une adresse est donnée, le compte naît sans mot de passe et un
        e-mail invite la personne à choisir le sien ; le mot de passe renvoyé est alors None."""
        username, prof, email = self._clean_username(username), self._profile(profile), self._clean_email(email)
        password = temporary_password()
        user = User(
            username=username,
            email=email,
            name=(name or "").strip() or None,
            instance_id=self.instance,
            profile=prof,
            password_hash=hash_password(password),
            must_change_password=True,
        )
        with self.db.session() as s:
            if s.scalar(select(User.id).where(User.username == username)) is not None:
                raise AuthError("username_taken", 409)
            if email:
                self._check_email(s, email)
            s.add(user)
            try:
                s.flush()
            except IntegrityError:
                raise AuthError("username_taken", 409) from None
            if invite and enqueue(s, INVITE, user):
                user.password_hash, user.must_change_password, password = None, False, None
        return user, password

    def send_link(self, user_id: int) -> User:
        """Envoie un lien pour choisir un mot de passe : une nouvelle invitation si le compte n'est pas activé. Son mot
        de passe actuel reste valable tant que le lien n'a pas servi."""
        with self.db.session() as s:
            user = self._mine(s, user_id)
            if self._disabled(s, user.instance_id):
                raise AuthError("instance_disabled", 409)
            if not user.email:
                raise AuthError("no_email", 409)
            if not enqueue(s, RESET if user.password_hash else INVITE, user):
                raise AuthError("mail_disabled", 409)
            return user

    def _owners(self, s) -> int:
        return (
            s.scalar(
                select(func.count())
                .select_from(User)
                .where(User.instance_id == self.instance, User.profile == UserProfile.OWNER)
            )
            or 0
        )

    def update_user(self, user_id: int, *, name=None, username=None, profile=None, email=None, acting: User) -> User:
        # sans écriture anticipée : un identifiant déjà pris se découvre au `flush` ci-dessous, pas dans une lecture
        with self.db.session() as s, s.no_autoflush:
            user = self._mine(s, user_id)
            if name is not None:
                user.name = name.strip() or None
            if username is not None:
                user.username = self._clean_username(username)
            if email is not None and (address := self._clean_email(email)) != user.email:
                if address:
                    self._check_email(s, address)
                user.email = address
                links.revoke(s, user.id)  # l'ancienne adresse ne doit plus pouvoir ouvrir le compte
            if profile is not None:
                new = self._profile(profile)
                if new is not user.profile:
                    if user.profile is UserProfile.OWNER and self._owners(s) <= 1:
                        raise AuthError("last_owner", 409)
                    user.profile = new
                    # changer de profil déconnecte : les droits d'une session ouverte ne doivent pas survivre
                    s.query(AuthSession).filter(AuthSession.user_id == user.id).delete()
            try:
                s.flush()
            except IntegrityError as e:
                raise AuthError("email_taken" if "email" in str(e.orig) else "username_taken", 409) from None
            return user

    def delete_user(self, user_id: int, *, acting: User) -> None:
        with self.db.session() as s:
            user = self._mine(s, user_id)
            if user.id == acting.id:
                raise AuthError("cannot_delete_self", 409)
            if user.profile is UserProfile.OWNER and self._owners(s) <= 1:
                raise AuthError("last_owner", 409)
            s.delete(user)
        if self.forget:
            self.forget(user_id)
