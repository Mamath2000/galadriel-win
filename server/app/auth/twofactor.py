"""Double authentification des comptes d'instance (homelab#419) : application d'authentification (TOTP), codes de
secours, appareils de confiance. Clés d'accès : `passkeys.py`.

Deux services s'en servent : l'application frontale (étapes de connexion, « Mon compte ») et celle de chaque instance
(réinitialisation d'un compte par son propriétaire). `clear` sert aussi à la console, qui n'a pas la clé.

Un code ne sert qu'une fois, même à deux requêtes parallèles : chaque vérification finit par une écriture
conditionnelle, et seule celle qui a modifié une ligne réussit.
"""

from __future__ import annotations

from datetime import UTC

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from ..db.core import AuthSession, InstanceRecord, RecoveryCode, User
from ..mail.queue import enqueue
from ..mail.templates import TWO_FACTOR_OFF, TWO_FACTOR_ON, TWO_FACTOR_RESET, when_text
from . import devices, passkeys, totp
from .service import Accounts
from .sessions import AuthError
from .vault import Vault, VaultError


def clear(s: Session, user: User) -> None:
    """Retire tout second facteur d'un compte et ferme ses sessions ; le mot de passe reste le même."""
    user.totp_secret = user.totp_enabled_at = user.totp_last_step = None
    for table in (RecoveryCode, AuthSession):
        s.execute(delete(table).where(table.user_id == user.id))
    devices.forget(s, user.id)
    passkeys.clear(s, user.id)
    enqueue(s, TWO_FACTOR_RESET, user, {"when": when_text()})


class TwoFactor:
    def __init__(self, accounts: Accounts, vault: Vault | None):
        self.accounts, self.vault = accounts, vault
        self.db = accounts.db

    @property
    def available(self) -> bool:
        """Faux dans le moteur local de GalWin et sans `GALADRIEL_TOTP_KEY`."""
        return self.vault is not None and not self.accounts.local

    def _need_vault(self) -> Vault:
        if self.vault is None or self.accounts.local:
            raise AuthError("two_factor_unavailable", 409)
        return self.vault

    def _timestamp(self) -> float:
        return self.accounts.now().replace(tzinfo=UTC).timestamp()

    def _days(self, s: Session, user: User) -> int:
        record = s.get(InstanceRecord, user.instance_id)
        return record.trusted_days if record else 0

    # --- codes ---------------------------------------------------------------------------------------------

    def _use_code(self, user: User, code: str) -> bool:
        """Consomme un code de l'application ou un code de secours."""
        vault = self._need_vault()
        code = totp.clean(code)
        with self.db.session() as s:
            row = s.get(User, user.id)
            if row is None or row.totp_enabled_at is None:
                return False
            if not totp.is_totp(code):
                digest = vault.digest(code, user.id)
                spent = delete(RecoveryCode).where(RecoveryCode.user_id == user.id, RecoveryCode.digest == digest)
                used = s.execute(spent).rowcount == 1
                if used:
                    left = s.scalar(
                        select(func.count()).select_from(RecoveryCode).where(RecoveryCode.user_id == user.id)
                    )
            else:
                try:
                    step = totp.matching_step(vault.decrypt(row.totp_secret or "", user.id), code, self._timestamp())
                except VaultError:
                    raise AuthError("two_factor_unreadable", 409) from None
                if step is None:
                    return False
                fresh = or_(User.totp_last_step.is_(None), User.totp_last_step < step)
                q = update(User).where(User.id == user.id, User.totp_enabled_at.is_not(None), fresh)
                return s.execute(q.values(totp_last_step=step)).rowcount == 1
        if used:
            self.accounts.journal(user, f"Code de secours utilisé par {user.username}, il en reste {left}")
        return used

    def check_code(self, user: User, code: str) -> None:
        """Code demandé à la connexion ; lève s'il est faux, déjà utilisé, ou après trop d'essais."""
        self._need_vault()
        self.accounts.attempt(user, "code", "Code", lambda: self._use_code(user, code), AuthError("invalid_code", 403))

    def _new_recovery_codes(self, s: Session, user_id: int) -> list[str]:
        vault, codes = self._need_vault(), totp.new_recovery_codes()
        s.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user_id))
        s.add_all(RecoveryCode(user_id=user_id, digest=vault.digest(totp.clean(c), user_id)) for c in codes)
        return codes

    # --- activation ----------------------------------------------------------------------------------------

    def setup(self, user: User) -> dict:
        """Nouveau secret, en attente de son premier code. L'appelant a vérifié le mot de passe."""
        vault, secret = self._need_vault(), totp.new_secret()
        with self.db.session() as s:
            q = update(User).where(User.id == user.id, User.totp_enabled_at.is_(None))
            values = {"totp_secret": vault.encrypt(secret, user.id), "totp_last_step": None}
            if s.execute(q.values(values)).rowcount != 1:
                raise AuthError("two_factor_already_on", 409)
        return {"secret": secret, "uri": totp.uri(secret, user.username)}

    def enable(self, user: User, code: str, keep_session: str) -> list[str]:
        """Active avec le premier code de l'application, ferme les autres sessions du compte, et rend les codes de
        secours, montrés cette fois seulement."""
        vault = self._need_vault()
        codes: list[str] = []

        def check() -> bool:
            with self.db.session() as s:
                pending, enabled = s.execute(
                    select(User.totp_secret, User.totp_enabled_at).where(User.id == user.id)
                ).one()
            if enabled is not None:
                raise AuthError("two_factor_already_on", 409)
            if not pending:
                raise AuthError("two_factor_not_started", 409)
            try:
                step = totp.matching_step(vault.decrypt(pending, user.id), totp.clean(code), self._timestamp())
            except VaultError:
                raise AuthError("two_factor_not_started", 409) from None
            if step is None:
                return False
            now = self.accounts.now()
            with self.db.session() as s:
                # ce code compte comme utilisé ; un secret remplacé entre-temps n'est pas activé
                q = update(User).where(User.id == user.id, User.totp_secret == pending, User.totp_enabled_at.is_(None))
                if s.execute(q.values(totp_enabled_at=now, totp_last_step=step)).rowcount != 1:
                    raise AuthError("two_factor_not_started", 409)
                codes.extend(self._new_recovery_codes(s, user.id))
                devices.forget(s, user.id)
                s.execute(delete(AuthSession).where(AuthSession.user_id == user.id, AuthSession.id != keep_session))
                s.execute(update(AuthSession).where(AuthSession.id == keep_session).values(factor_at=now))
                enqueue(s, TWO_FACTOR_ON, s.get(User, user.id), {"when": when_text()})
            return True

        self.accounts.attempt(user, "enable", "Code d'activation", check, AuthError("invalid_code", 403))
        self.accounts.journal(user, f"Double authentification activée par {user.username}")
        return codes

    def disable(self, user: User, password: str | None) -> None:
        self._need_vault()
        self.accounts.confirm_password(user, password)
        with self.db.session() as s:
            # l'obligation est vérifiée par l'écriture elle-même : elle a pu être posée à l'instant
            required = select(InstanceRecord.id).where(
                InstanceRecord.id == User.instance_id, InstanceRecord.require_2fa.is_(True)
            )
            q = update(User).where(User.id == user.id, User.totp_enabled_at.is_not(None), ~required.exists())
            done = s.execute(q.values(totp_secret=None, totp_enabled_at=None, totp_last_step=None)).rowcount == 1
            if not done:
                on = s.scalar(select(User.totp_enabled_at).where(User.id == user.id)) is not None
                raise AuthError("two_factor_required" if on else "two_factor_off", 409)
            s.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
            devices.forget(s, user.id)
            enqueue(s, TWO_FACTOR_OFF, s.get(User, user.id), {"when": when_text()})
        self.accounts.journal(user, f"Double authentification désactivée par {user.username}")

    def renew_recovery_codes(self, user: User, password: str | None) -> list[str]:
        self._need_vault()
        self._need_enabled(user)
        self.accounts.confirm_password(user, password)
        with self.db.session() as s:
            codes = self._new_recovery_codes(s, user.id)
        self.accounts.journal(user, f"Codes de secours de {user.username} remplacés")
        return codes

    @staticmethod
    def _need_enabled(user: User) -> None:
        if user.totp_enabled_at is None:
            raise AuthError("two_factor_off", 409)

    def reset(self, user_id: int, *, acting: User, password: str | None) -> User:
        """Le propriétaire retire le second facteur d'un autre compte de son instance (téléphone perdu)."""
        if self.accounts.local:
            raise AuthError("two_factor_unavailable", 409)
        user = self.accounts.get_user(user_id)  # d'une autre instance : introuvable
        if user.id == acting.id:
            raise AuthError("cannot_reset_self", 409)
        self.accounts.confirm_password(acting, password)
        with self.db.session() as s:
            user = s.get(User, user_id)
            if user is None:
                raise AuthError("user_not_found", 404)
            clear(s, user)
        return user

    # --- réglages de l'instance ----------------------------------------------------------------------------

    @staticmethod
    def _missing(instance: str):
        """Les comptes activés de l'instance sans double authentification ; un invité l'activera en arrivant."""
        return select(User).where(
            User.instance_id == instance, User.password_hash.is_not(None), User.totp_enabled_at.is_(None)
        )

    def policy(self, instance: str) -> dict:
        with self.db.session() as s:
            record = s.get(InstanceRecord, instance)
            missing = s.scalars(self._missing(instance).order_by(User.username))
            return {
                "available": self.available,
                "require_2fa": bool(record and record.require_2fa),
                "trusted_days": record.trusted_days if record else 0,
                "missing": [{"id": u.id, "username": u.username, "name": u.name} for u in missing],
            }

    def set_policy(self, instance: str, *, require: bool, days: int) -> list[str]:
        """Règle l'instance ; rend ce qui a changé, pour le journal. Lève `two_factor_missing` si un compte activé n'a
        pas la double authentification : la rendre obligatoire l'enfermerait dehors s'il n'a plus son téléphone."""
        self._need_vault()
        with self.db.session() as s:
            record = s.get(InstanceRecord, instance)
            before = (record.require_2fa, record.trusted_days)
            q = update(InstanceRecord).where(InstanceRecord.id == instance)
            if require and not before[0]:
                # vérifié par l'écriture elle-même : un compte a pu la désactiver à l'instant
                q = q.where(~self._missing(instance).exists())
            if s.execute(q.values(require_2fa=require, trusted_days=days)).rowcount != 1:
                raise AuthError("two_factor_missing", 409)
        changes = []
        if require != before[0]:
            changes.append("Double authentification " + ("rendue obligatoire" if require else "rendue facultative"))
        if days != before[1]:
            changes.append(f"Appareils de confiance : {days} jours au lieu de {before[1]}")
        return changes

    # --- état et appareils de confiance --------------------------------------------------------------------

    def state(self, user: User) -> dict:
        now = self.accounts.now()
        with self.db.session() as s:
            days = self._days(s, user)
            record = s.get(InstanceRecord, user.instance_id)
            left = s.scalar(select(func.count()).select_from(RecoveryCode).where(RecoveryCode.user_id == user.id))
            return {
                "available": self.available,
                "enabled": user.totp_enabled_at is not None,
                "enabled_at": user.totp_enabled_at,
                "required": bool(record and record.require_2fa),
                "recovery_codes": left,
                "trusted_days": days,
                "devices": [
                    {
                        "id": d.id,
                        "created_at": d.created_at,
                        "last_used_at": d.last_used_at,
                        "expires_at": end,
                        "ip": d.ip,
                        "user_agent": d.user_agent,
                    }
                    for d, end in devices.listing(s, user.id, days, now)
                ],
            }

    def trust(self, user: User, session_id: str, *, ip: str, user_agent: str | None) -> tuple[str, int]:
        """Retient l'appareil de cette session ; rend le jeton du cookie et sa durée en jours."""
        self._need_vault()
        self._need_enabled(user)
        if not self.accounts.factor_is_recent(user, session_id):
            raise AuthError("second_factor_required", 403)
        with self.db.session() as s:
            days = self._days(s, user)
            token = devices.add(s, user.id, days, self.accounts.now(), ip=ip, user_agent=user_agent)
        self.accounts.journal(user, f"Appareil de confiance ajouté par {user.username} depuis {ip}, pour {days} jours")
        return token, days

    def forget_device(self, user: User, device_id: str) -> None:
        with self.db.session() as s:
            if not devices.forget(s, user.id, device_id):
                raise AuthError("device_not_found", 404)
        self.accounts.journal(user, f"Appareil de confiance révoqué par {user.username}")
