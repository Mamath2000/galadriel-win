"""Appareils de confiance (homelab#419) : le code n'y est pas redemandé pendant quelques jours, le mot de passe si.

La durée est celle de l'instance (`InstanceRecord.trusted_days`), relue à chaque connexion : la raccourcir vaut aussi
pour les appareils déjà acceptés, l'allonger ne vaut que pour les suivants. Chaque fonction agit dans la transaction de
l'appelant."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..db.core import TrustedDevice
from .passwords import random_token
from .sessions import _sha256

COOKIE = "galadriel_trusted"
PATH = "/api/auth"  # le cookie ne part qu'à la connexion


def cookie_name(user_id: int) -> str:
    """Un cookie par compte : deux personnes peuvent se servir du même navigateur."""
    return f"{COOKIE}_{user_id}"


def ends(device: TrustedDevice, days: int) -> datetime:
    return min(device.expires_at, device.created_at + timedelta(days=days))


def add(s: Session, user_id: int, days: int, now: datetime, *, ip: str | None, user_agent: str | None) -> str:
    """Retient l'appareil ; renvoie le jeton à garder en cookie."""
    s.execute(delete(TrustedDevice).where(TrustedDevice.user_id == user_id, TrustedDevice.expires_at <= now))
    token = random_token()
    s.add(
        TrustedDevice(
            id=_sha256(token),
            user_id=user_id,
            created_at=now,
            last_used_at=now,
            expires_at=now + timedelta(days=days),
            ip=(ip or "")[:64] or None,
            user_agent=(user_agent or "")[:256] or None,
        )
    )
    return token


def recognise(s: Session, user_id: int, token: str | None, days: int, now: datetime) -> bool:
    device = s.get(TrustedDevice, _sha256(token)) if token else None
    if device is None or device.user_id != user_id or ends(device, days) <= now:
        return False
    device.last_used_at = now
    return True


def listing(s: Session, user_id: int, days: int, now: datetime) -> list[tuple[TrustedDevice, datetime]]:
    """Les appareils encore valables d'un compte et leur fin, le dernier utilisé d'abord."""
    rows = s.scalars(
        select(TrustedDevice).where(TrustedDevice.user_id == user_id).order_by(TrustedDevice.last_used_at.desc())
    )
    return [(d, end) for d in rows if (end := ends(d, days)) > now]


def forget(s: Session, user_id: int, device_id: str | None = None) -> int:
    """Révoque un appareil du compte, ou tous."""
    q = delete(TrustedDevice).where(TrustedDevice.user_id == user_id)
    return s.execute(q if device_id is None else q.where(TrustedDevice.id == device_id)).rowcount
