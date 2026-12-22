"""Liens à usage unique des e-mails : activer un compte invité, choisir un nouveau mot de passe.

Le jeton est dans le fragment de l'adresse (`/#/activation/<jeton>`) : le navigateur ne l'envoie jamais au serveur, il
n'apparaît donc dans aucun journal de serveur. La page le transmet dans le corps d'une requête.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..auth.passwords import random_token
from ..db.core import AccountLink, User
from .templates import INVITE_DAYS, RESET_HOURS


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create(s: Session, user: User, now: datetime) -> str:
    """Nouveau lien ; renvoie son jeton, qui n'est gardé nulle part. Les liens précédents restent valables jusqu'à leur
    terme : un e-mail réessayé peut être arrivé deux fois."""
    s.execute(delete(AccountLink).where(AccountLink.expires_at <= now))
    token = random_token()
    life = timedelta(hours=RESET_HOURS) if user.password_hash else timedelta(days=INVITE_DAYS)
    s.add(AccountLink(id=_digest(token), user_id=user.id, created_at=now, expires_at=now + life))
    return token


def find(s: Session, token: str, now: datetime) -> User | None:
    """Le compte d'un lien encore valable."""
    q = select(User).join(AccountLink, AccountLink.user_id == User.id)
    return s.scalar(q.where(AccountLink.id == _digest(token), AccountLink.expires_at > now))


def take(s: Session, token: str, now: datetime) -> bool:
    """Consomme un lien valable. Deux utilisations simultanées : une seule obtient vrai."""
    q = delete(AccountLink).where(AccountLink.id == _digest(token), AccountLink.expires_at > now)
    return s.execute(q).rowcount == 1


def revoke(s: Session, user_id: int) -> None:
    """Plus aucun lien valable : mot de passe défini, réinitialisé, ou adresse changée."""
    s.execute(delete(AccountLink).where(AccountLink.user_id == user_id))
