"""État et journal d'une instance, pour son propriétaire : `/api/settings/status` et `/api/settings/log`.

L'état ne donne que des nombres. Le journal rassemble, sans rien écrire lui-même, ce que l'application inscrit déjà :
l'audit (comptes, partages, accès) et les opérations en échec dans la base de l'instance ; les e-mails, la synchro des
téléphones et les actions de la console dans la base commune, limitées à cette instance. Jamais le contenu d'un e-mail.
"""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Query
from sqlalchemy import func, or_, select

from .atelier.inbox import InboxLot
from .auth.sessions import utcnow
from .db import Database
from .db.core import (
    ConsoleEvent,
    Mail,
    MailStatus,
    SyncDevice,
    SyncFolder,
    SyncRequest,
    SyncRequestStatus,
    User,
)
from .db.models import Album, AuditEvent, Favorite, Folder, LibraryOp, OpStatus, Photo, Share
from .instance import Instance
from .usage import Usage
from .video import VIDEO_EXTS

Source = Literal["account", "share", "mail", "sync", "file", "console"]

MAILS = {
    "invite": "Invitation",
    "reset": "Lien de mot de passe",
    "share": "Partage reçu",
    "password_changed": "Mot de passe changé",
    "new_login": "Nouvelle connexion",
    "inbox_waiting": "Photos en attente",
    "sync_device": "Nouveau téléphone",
    "sync_station": "Nouveau PC GalWin",
    "two_factor_on": "Double authentification activée",
    "two_factor_off": "Double authentification désactivée",
    "two_factor_reset": "Double authentification réinitialisée",
    "passkey_added": "Clé d'accès ajoutée",
    "passkey_removed": "Clé d'accès retirée",
}


def _utc(at: datetime | None, *, local: bool = False) -> str | None:
    """Dates de la base commune : en UTC ; de l'audit, des opérations et de l'index : à l'heure du serveur."""
    if at is None:
        return None
    return (at.astimezone(UTC) if local else at.replace(tzinfo=UTC)).isoformat(timespec="seconds")


class Overview:
    def __init__(self, instance: Instance, core: Database):
        self.instance, self.core = instance, core
        paths = instance.paths
        self.roots = {
            "library": paths.library,
            "inbox": paths.inbox,
            "atelier": paths.atelier,
            "archive": paths.archive,
            "state": paths.state,
        }
        self.usage = Usage(lambda part: [self.roots[part]])

    # --- état ---
    def status(self) -> dict:
        now = utcnow()
        with self.instance.db.session() as s:

            def count(model, *where) -> int:
                return s.scalar(select(func.count()).select_from(model).where(*where)) or 0

            valid = (Share.active.is_(True), or_(Share.expires_at.is_(None), Share.expires_at > now))
            link = or_(Share.secret_expires_at.is_(None), Share.secret_expires_at > now)
            is_video = or_(*(func.lower(Photo.rel_path).like(f"%{ext}") for ext in sorted(VIDEO_EXTS)))
            videos = count(Photo, is_video)
            library = {
                "photos": count(Photo) - videos,
                "videos": videos,
                "videos_size": s.scalar(select(func.sum(Photo.size)).where(is_video)) or 0,
                "undated": count(Photo, Photo.year.is_(None)),
                "favorites": count(Favorite),
                "folders": count(Folder, Folder.rel_path != ""),
                "albums": count(Album),
                "indexed_at": _utc(s.scalar(select(func.max(Photo.indexed_at))), local=True),
            }
            shares = {
                "total": count(Share),
                "active": count(Share, *valid),
                "links": count(Share, *valid, Share.secret_hash.is_not(None), link),
                "accesses": s.scalar(select(func.sum(Share.access_count))) or 0,
                "last_access_at": _utc(s.scalar(select(func.max(Share.last_access_at)))),
            }
        atelier = self.instance.atelier
        lots = atelier.lots()
        known = self.usage.get(list(self.roots))
        try:
            disk = shutil.disk_usage(self.instance.paths.library)
        except OSError:
            disk = None
        return {
            "library": library,
            "scan": self.instance.scan_job.status(),
            "shares": shares,
            "users": self._users(),
            "atelier": {"lots": len(lots), "photos": sum(len(atelier.photos(lot)) for lot in lots)},
            "storage": {
                "parts": self._parts(known),
                "measuring": self.usage.running or len(known) < len(self.roots),
                "free": disk.free if disk else None,
                "total": disk.total if disk else None,
            },
            "backup_running": self.instance.frozen,
        }

    def _parts(self, known: dict) -> dict[str, int | None]:
        """Taille de chaque dossier ; l'atelier, rangé dans la boîte d'arrivée (homelab#507), n'y est pas compté deux
        fois."""
        parts = {part: known[part].size if part in known else None for part in self.roots}
        inbox, atelier = parts["inbox"], parts["atelier"]
        if inbox is not None and atelier is not None and self.roots["atelier"].is_relative_to(self.roots["inbox"]):
            parts["inbox"] = max(inbox - atelier, 0)
        return parts

    def _users(self) -> list[dict]:
        """Chaque compte, son téléphone et ce qui l'attend dans la boîte d'arrivée ; une ligne sans compte pour les lots
        déposés autrement."""
        with self.core.session() as s:
            users = list(s.scalars(select(User).where(User.instance_id == self.instance.id).order_by(User.id)))
            phones = {
                d.user_id: d for d in s.scalars(select(SyncDevice).where(SyncDevice.instance_id == self.instance.id))
            }
            folders = list(s.scalars(select(SyncFolder).where(SyncFolder.instance_id == self.instance.id)))
        owner_of = {f.dirname: f.user_id for f in folders}
        by_name = {u.username: u.id for u in users}
        received: dict[int | None, list[InboxLot]] = {}
        for lot in self.instance.inbox.lots():
            if not (lot.ready or lot.pending):
                continue
            # un lot garde le nom de son utilisateur (« <identifiant> - … ») même une fois le téléphone retiré
            owner = owner_of.get(lot.name) or by_name.get(lot.name.partition(" - ")[0])
            received.setdefault(owner, []).append(lot)

        def inbox(lots: list[InboxLot]) -> dict:
            size = 0
            for p in (p for lot in lots for p in lot.ready):
                try:
                    size += p.stat().st_size
                except OSError:  # lot ouvert entre-temps
                    continue
            return {
                "lots": sum(1 for lot in lots if lot.photos),
                "photos": sum(lot.photos for lot in lots),
                "receiving": sum(len(lot.pending) for lot in lots),
                "size": size,
            }

        out = [
            {
                "id": u.id,
                "name": u.name or u.username,
                "profile": u.profile.value,
                "activated": u.password_hash is not None,
                "last_login_at": _utc(u.last_login_at),
                "phone": phones[u.id].name if u.id in phones else None,
                "phone_shares": sum(1 for f in folders if f.user_id == u.id and f.removed_at is None),
                "inbox": inbox(received.get(u.id, [])),
            }
            for u in users
        ]
        if None in received:
            out.append({"id": None, "name": None, "inbox": inbox(received[None])})
        return out

    # --- journal ---
    def log(self, *, source: Source | None, errors: bool, limit: int) -> list[dict]:
        """Les `limit` derniers événements, du plus récent au plus ancien."""
        out: list[dict] = []

        def add(
            source: Source, at: str, summary: str, *, by: str | None = None, error: str | None = None, level="info"
        ):
            out.append({"source": source, "at": at, "by": by, "summary": summary, "error": error, "level": level})

        def wanted(*names: Source) -> bool:
            return source is None or source in names

        with self.instance.db.session() as s:
            if wanted("account", "share") and not errors:
                # la synchro a son propre journal (`SyncRequest`) ; « access » : ouverture d'un partage
                q = select(AuditEvent).where(AuditEvent.kind != "sync")
                if source == "account":
                    q = q.where(AuditEvent.kind == "account")
                elif source == "share":
                    q = q.where(AuditEvent.kind.in_(["share", "access"]))
                for e in s.scalars(q.order_by(AuditEvent.id.desc()).limit(limit)):
                    kind = "account" if e.kind == "account" else "share"
                    add(kind, _utc(e.at, local=True), e.summary, by=e.username)
            if wanted("file"):
                q = select(LibraryOp).where(LibraryOp.status == OpStatus.FAILED)
                for o in s.scalars(q.order_by(LibraryOp.id.desc()).limit(limit)):
                    at = _utc(o.created_at, local=True)
                    add("file", at, o.summary, by=o.username, error=o.error or "Opération annulée", level="error")
        with self.core.session() as s:
            mine = self.instance.id
            if wanted("mail"):
                q = select(Mail).where(Mail.instance_id == mine, Mail.user_id.is_not(None))
                if errors:
                    q = q.where(or_(Mail.status == MailStatus.FAILED, Mail.error.is_not(None)))
                for m in s.scalars(q.order_by(Mail.id.desc()).limit(limit)):
                    failed = m.status is MailStatus.FAILED
                    level = "error" if failed else "warn" if m.status is MailStatus.PENDING else "info"
                    state = {"pending": " (en attente)", "failed": " (échec)", "cancelled": " (annulé)"}
                    what = f"{MAILS.get(m.kind, m.kind)} : {m.recipient}{state.get(m.status.value, '')}"
                    add("mail", _utc(m.created_at), what, error=m.error, level=level)
            if wanted("sync"):
                q = select(SyncRequest, User).outerjoin(User, User.id == SyncRequest.user_id)
                q = q.where(SyncRequest.instance_id == mine)
                if errors:
                    q = q.where(SyncRequest.status == SyncRequestStatus.FAILED)
                for r, u in s.execute(q.order_by(SyncRequest.id.desc()).limit(limit)).all():
                    level = {"failed": "error", "pending": "warn"}.get(r.status.value, "info")
                    text = r.summary[:1].upper() + r.summary[1:]
                    add("sync", _utc(r.created_at), text, by=u.username if u else None, error=r.error, level=level)
            if wanted("console") and not errors:
                q = select(ConsoleEvent).where(ConsoleEvent.instance_id == mine)
                for c in s.scalars(q.order_by(ConsoleEvent.id.desc()).limit(limit)):
                    add("console", _utc(c.at), c.summary)
        out.sort(key=lambda e: e["at"], reverse=True)
        return out[:limit]


def create_router(overview: Overview) -> APIRouter:
    router = APIRouter()

    @router.get("/api/settings/status")
    def status():
        return overview.status()

    @router.get("/api/settings/log")
    def log(source: Source | None = None, errors: bool = False, limit: int = Query(200, ge=1, le=500)):
        return overview.log(source=source, errors=errors, limit=limit)

    return router
