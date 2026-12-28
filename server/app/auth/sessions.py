"""Mots de passe, sessions et connexion : la mécanique commune aux comptes d'une instance (`service.AuthService`) et
au gestionnaire de la console (`console.managers.ManagerAuth`).

Chacun fournit ses tables (`Account`, `Session`) et, s'il y a lieu, le périmètre de ses comptes (`_scope`) : un compte
hors périmètre n'existe pas pour le service.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

from sqlalchemy import func, select

from ..db import Database
from .limits import Attempts, LoginLimits, account_key
from .passwords import hash_password, password_problem, random_token, temporary_password, verify_password

log = logging.getLogger("galadriel.auth")

# Une utilisation déplace le délai d'inactivité au plus une fois par minute : une écriture, pas une par requête.
TOUCH_EVERY = timedelta(seconds=60)
# Étapes d'une connexion (homelab#419). Seule une session `FULL` ouvre l'application ; les autres n'ouvrent que les
# routes de leur étape, et ferment au bout de cette durée, sans prolongation.
FULL, TOTP, ENROLL = "full", "totp", "enroll"
STAGES = (FULL, TOTP, ENROLL)
STAGE_LIFETIME = {TOTP: timedelta(minutes=10), ENROLL: timedelta(minutes=15)}
_USERNAME = re.compile(r"^[a-z0-9][a-z0-9._@-]{1,63}$")


class AuthError(Exception):
    """Erreur d'authentification ou de gestion des comptes : `code` est lisible par l'interface."""

    def __init__(self, code: str, status: int = 400, retry_after: int | None = None):
        super().__init__(code)
        self.code, self.status, self.retry_after = code, status, retry_after


def utcnow() -> datetime:
    """Date naïve en UTC, comme celles stockées en base."""
    return datetime.now(UTC).replace(tzinfo=None)


def too_many(wait: float) -> AuthError:
    return AuthError("too_many_attempts", 429, retry_after=max(1, int(wait + 0.999)))


def _sha256(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class SessionService:
    Account: ClassVar[Any]  # table des comptes
    Session: ClassVar[Any]  # table de leurs sessions

    def __init__(
        self,
        db: Database,
        *,
        idle_hours: float = 12,
        max_days: float = 7,
        now: Callable[[], datetime] = utcnow,
        limits: LoginLimits | None = None,
        attempts: Attempts | None = None,
    ):
        self.db = db  # base commune
        self.idle = timedelta(hours=idle_hours)
        self.max = timedelta(days=max_days)
        self.now = now
        self.limits = limits or LoginLimits()
        self.attempts = attempts or Attempts()

    def _scope(self) -> list:
        """Conditions que doit remplir un compte pour exister ici."""
        return []

    def place(self, user: Any) -> str | None:
        """Nom de l'instance du compte ; aucun pour un gestionnaire de la console."""
        return None

    def _password_set(self, s, user: Any, *, announce: bool) -> None:
        """Appelé, dans la même transaction, quand un mot de passe est défini. `announce` : par la personne elle-même,
        à la place d'un autre qu'elle avait choisi."""

    def _check_open(self, user: Any) -> None:
        """Lève si le compte ne peut pas ouvrir de session (instance désactivée)."""

    def _next_stage(self, user: Any, *, factor: bool, trusted: str | None) -> str:
        """L'étape où entre un compte dont le mot de passe est bon ; `factor` : le second facteur vient d'être validé,
        `trusted` : jeton d'appareil de confiance. La console n'a pas d'étape."""
        return FULL

    def journal(self, user: Any, summary: str, *, later: bool = False) -> None:
        """Inscrit un événement de connexion au journal de l'instance ; `later` : sans attendre l'écriture."""

    def _mine(self, s, user_id: int):
        user = s.scalar(select(self.Account).where(self.Account.id == user_id, *self._scope()))
        if user is None:
            raise AuthError("user_not_found", 404)
        return user

    def count_accounts(self) -> int:
        with self.db.session() as s:
            return s.scalar(select(func.count()).select_from(self.Account).where(*self._scope())) or 0

    def get_user(self, user_id: int):
        with self.db.session() as s:
            return self._mine(s, user_id)

    @staticmethod
    def _clean_username(username: str) -> str:
        name = account_key(username)
        if not _USERNAME.match(name):
            raise AuthError("invalid_username", 422)
        return name

    # --- mots de passe --------------------------------------------------------------------------------------

    def reset_password(self, user_id: int) -> str:
        """Nouveau mot de passe temporaire ; ferme les sessions ouvertes du compte."""
        password = temporary_password()
        with self.db.session() as s:
            user = self._mine(s, user_id)
            user.password_hash = hash_password(password)
            user.must_change_password = True
            self._password_set(s, user, announce=False)
            s.query(self.Session).filter(self.Session.user_id == user.id).delete()
        return password

    def attempt(self, user: Any, key: str, what: str, check: Callable[[], bool], error: AuthError) -> None:
        """Un essai limité de `what` par ce compte : lève `error` si `check` échoue, 429 s'il faut encore attendre."""
        wait, cost = self.attempts.take(f"{key}:{user.id}")
        if wait:
            raise too_many(wait)
        if not check():
            self.journal(user, f"{what} refusé pour {user.username}")
            if cost:
                self.journal(user, f"Trop d'essais pour {user.username} ({what.lower()}) : blocage temporaire")
            raise error
        self.attempts.succeeded(f"{key}:{user.id}")

    def confirm_password(self, user: Any, password: str | None, code: str = "invalid_credentials") -> None:
        """Mot de passe redemandé à une personne déjà connectée ; lève si ce n'est pas le bon."""

        def check() -> bool:
            with self.db.session() as s:
                digest = s.scalar(select(self.Account.password_hash).where(self.Account.id == user.id))
            return bool(password) and verify_password(password, digest)

        self.attempt(user, "password", "Mot de passe redemandé", check, AuthError(code, 403))

    def change_password(self, user: Any, current: str | None, new: str, keep_session: str | None) -> None:
        # avec un mot de passe temporaire, l'utilisateur vient de s'authentifier avec : pas besoin de le retaper
        if not user.must_change_password:
            self.confirm_password(user, current)
        problem = password_problem(new, user.username)
        if problem:
            raise AuthError(problem, 422)
        with self.db.session() as s:
            row = self._mine(s, user.id)
            self._password_set(s, row, announce=not row.must_change_password)
            row.password_hash = hash_password(new)
            row.must_change_password = False
            # changer son mot de passe ferme ses autres sessions
            q = s.query(self.Session).filter(self.Session.user_id == user.id)
            if keep_session:
                q = q.filter(self.Session.id != keep_session)
            q.delete()

    # --- sessions ------------------------------------------------------------------------------------------

    def open_session(
        self, user: Any, ip: str | None, user_agent: str | None, *, stage: str = FULL, factor: bool = False
    ) -> str:
        """`factor` : le second facteur vient d'être validé."""
        token = random_token()
        now = self.now()
        ends = now + STAGE_LIFETIME.get(stage, self.max)
        extra = {} if stage == FULL and not factor else {"stage": stage, "factor_at": now if factor else None}
        with self.db.session() as s:
            s.add(
                self.Session(
                    id=_sha256(token),
                    user_id=user.id,
                    created_at=now,
                    last_seen_at=now,
                    ends_at=ends,
                    expires_at=min(ends, now + self.idle),
                    ip=(ip or "")[:64] or None,
                    user_agent=(user_agent or "")[:256] or None,
                    **extra,
                )
            )
        return token

    def session_ends(self, token: str) -> datetime | None:
        with self.db.session() as s:
            row = s.get(self.Session, _sha256(token))
            return row.ends_at if row else None

    def session_user(
        self,
        token: str | None,
        *,
        ip: str | None = None,
        user_agent: str | None = None,
        background: bool = False,
        stages: tuple[str, ...] = (FULL,),
    ) -> tuple[Any, str] | None:
        """Compte et identifiant de la session du jeton, ou None. Une session en attente du second facteur n'est
        reconnue que si `stages` le demande : partout ailleurs, elle n'existe pas (homelab#419). Une utilisation (pas un
        rafraîchissement de fond de l'interface) repousse le délai d'inactivité."""
        if not token:
            return None
        sid, now = _sha256(token), self.now()
        with self.db.session() as s:
            row = s.get(self.Session, sid)
            if row is None or row.expires_at <= now or getattr(row, "stage", FULL) not in stages:
                return None
            user = s.scalar(select(self.Account).where(self.Account.id == row.user_id, *self._scope()))
            if user is None:
                return None
            if not background and now - row.last_seen_at >= TOUCH_EVERY:
                row.last_seen_at = now
                row.expires_at = min(row.ends_at, now + self.idle)
                row.ip = (ip or row.ip or "")[:64] or None
                row.user_agent = (user_agent or row.user_agent or "")[:256] or None
            return user, sid

    def stage_of(self, token: str | None) -> str | None:
        """L'étape de la session du jeton, ou None s'il n'y en a pas de valable."""
        return next((stage for stage in STAGES if self.session_user(token, background=True, stages=(stage,))), None)

    def close_session(self, token: str | None) -> None:
        if not token:
            return
        with self.db.session() as s:
            s.query(self.Session).filter(self.Session.id == _sha256(token)).delete()

    def list_sessions(self, user_id: int) -> list:
        with self.db.session() as s:
            rows = s.scalars(
                select(self.Session)
                .where(self.Session.user_id == user_id, self.Session.expires_at > self.now())
                .order_by(self.Session.last_seen_at.desc())
            )
            return [row for row in rows if getattr(row, "stage", FULL) == FULL]

    def delete_session(self, user_id: int, session_id: str) -> bool:
        """Ferme une session du compte (jamais celle d'un autre)."""
        with self.db.session() as s:
            return bool(
                s.query(self.Session).filter(self.Session.id == session_id, self.Session.user_id == user_id).delete()
            )

    def purge_expired(self) -> int:
        with self.db.session() as s:
            return s.query(self.Session).filter(self.Session.expires_at <= self.now()).delete()

    # --- connexion -----------------------------------------------------------------------------------------

    def authenticate(self, username: str, password: str, ip: str) -> Any:
        """Le compte, si le mot de passe est bon et qu'il peut ouvrir une session. N'en ouvre pas : voir `enter`."""
        account = account_key(username)
        wait = self.limits.wait(account, ip)
        if wait:
            raise too_many(wait)
        with self.db.session() as s:
            # un compte hors périmètre (une autre instance) n'existe pas ici
            user = s.scalar(select(self.Account).where(self.Account.username == account, *self._scope()))
        # scrypt s'exécute que le compte existe ou ait un mot de passe : même coût (homelab#292)
        usable = user is not None and bool(user.password_hash) and bool(password)
        ok = verify_password(password, user.password_hash if usable else None)
        if not (usable and ok):
            blocked = self.limits.failed(account, ip)
            log.warning("connexion refusée : compte %r depuis %s", account, ip)
            if user is not None:
                # `later` : une réponse plus lente dirait que le compte existe
                self.journal(user, f"Connexion refusée pour {account} depuis {ip} : mot de passe", later=True)
                if blocked:
                    self.journal(user, f"Trop d'essais pour {account} depuis {ip} : blocage temporaire", later=True)
            raise AuthError("invalid_credentials", 401)
        self.limits.succeeded(account, ip)
        self._check_open(user)  # après le mot de passe : ne renseigne que la personne elle-même
        return user

    def enter(
        self,
        user: Any,
        ip: str,
        user_agent: str | None,
        *,
        factor: bool = False,
        trusted: str | None = None,
        replace: str | None = None,
        how: str = "mot de passe",
    ) -> tuple[str, str]:
        """Ouvre la session d'une personne reconnue, à l'étape qui convient ; renvoie (jeton, étape). La connexion ne
        compte (date, journal) qu'une fois complète. `replace` : session en attente que celle-ci remplace."""
        self._check_open(user)
        stage = self._next_stage(user, factor=factor, trusted=trusted)
        if replace is not None:
            with self.db.session() as s:
                # une session en attente ne sert qu'une fois, même à deux requêtes parallèles
                if not s.query(self.Session).filter(self.Session.id == replace).delete():
                    raise AuthError("unauthorized", 401)
        token = self.open_session(user, ip, user_agent, stage=stage, factor=factor)
        if stage == FULL:
            with self.db.session() as s:
                s.get(self.Account, user.id).last_login_at = self.now()
            self.journal(user, f"Connexion de {user.username} depuis {ip} ({how})")
        return token, stage
