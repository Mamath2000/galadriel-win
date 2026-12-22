"""Dépôt d'un e-mail dans la file, depuis Galadriel ou la console. Rien n'est rédigé ni envoyé ici.

Les fonctions reçoivent la session de l'appelant : l'e-mail est déposé dans la même transaction que ce qu'il annonce.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth.sessions import utcnow
from ..db import Database
from ..db.core import Mail, MailState, MailStatus, Manager, User
from .templates import INVITE, RESET

# Un second dépôt pendant qu'un premier attend n'apporterait que deux fois le même e-mail.
_ONE_AT_A_TIME = {INVITE, RESET}


def mail_enabled(db: Database) -> bool:
    """La console a-t-elle de quoi envoyer ? Faux tant qu'elle n'a jamais démarré."""
    with db.session() as s:
        return _enabled(s)


def _enabled(s: Session) -> bool:
    state = s.get(MailState, 1)
    return state is not None and state.enabled


def set_enabled(db: Database, enabled: bool) -> None:
    with db.session() as s:
        s.merge(MailState(id=1, enabled=enabled, updated_at=utcnow()))


def enqueue(
    s: Session,
    kind: str,
    user: User,
    params: dict | None = None,
    *,
    ref: str | None = None,
    now: datetime | None = None,
) -> bool:
    """Dépose un e-mail pour un compte. Faux, sans rien déposer, si l'envoi n'est pas réglé ou si le compte n'a pas
    d'adresse."""
    if not user.email or not _enabled(s):
        return False
    if kind in _ONE_AT_A_TIME:
        waiting = select(Mail.id).where(
            Mail.user_id == user.id, Mail.kind == kind, Mail.status == MailStatus.PENDING, Mail.attempts == 0
        )
        if s.scalar(waiting.limit(1)) is not None:
            return True
    now = now or utcnow()
    s.add(
        Mail(
            kind=kind,
            status=MailStatus.PENDING,
            created_at=now,
            next_at=now,
            user_id=user.id,
            recipient=user.email,
            instance_id=user.instance_id,
            ref=ref,
            params=params or {},
        )
    )
    return True


def enqueue_managers(s: Session, kind: str, params: dict | None = None, *, instance_id: str | None = None) -> int:
    """Dépose une alerte pour chaque gestionnaire qui a donné une adresse (échec de sauvegarde : homelab#462)."""
    if not _enabled(s):
        return 0
    now, count = utcnow(), 0
    for manager in s.scalars(select(Manager).where(Manager.email.is_not(None))):
        s.add(
            Mail(
                kind=kind,
                status=MailStatus.PENDING,
                created_at=now,
                next_at=now,
                manager_id=manager.id,
                recipient=manager.email,
                instance_id=instance_id,
                params=params or {},
            )
        )
        count += 1
    return count


def already_told(s: Session, kind: str, ref: str, user_ids: set[int]) -> set[int]:
    """Parmi ces comptes, ceux à qui un e-mail sur le même sujet est déjà parti ou en attente."""
    if not user_ids:
        return set()
    told = select(Mail.user_id).where(
        Mail.kind == kind,
        Mail.ref == ref,
        Mail.user_id.in_(sorted(user_ids)),
        Mail.status.in_([MailStatus.PENDING, MailStatus.SENT]),
    )
    return set(s.scalars(told))
