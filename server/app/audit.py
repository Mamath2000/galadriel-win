"""Audit : qui a fait quoi (comptes, périmètres, partages), dans la table `audit_event` (homelab#417, #426, #427).

Jamais de secret ici : ni mot de passe, ni jeton de lien de partage. Le journal des opérations sur les fichiers
(`library_op`) reste à part : il sert à les annuler. `overview.py` montre l'ensemble au propriétaire.
"""

from __future__ import annotations

from datetime import datetime

from .db import Database
from .db.models import AuditEvent


def record(db: Database, username: str | None, kind: str, summary: str, share_id: int | None = None) -> None:
    """Inscrit un événement ; `kind` : `account`, `share`, `access`… Ne lève jamais : l'audit ne bloque pas l'action."""
    try:
        with db.session() as s:
            s.add(
                AuditEvent(
                    at=datetime.now().replace(microsecond=0),
                    username=username,
                    kind=kind,
                    summary=summary[:500],
                    share_id=share_id,
                )
            )
    except Exception:  # noqa: BLE001
        pass
