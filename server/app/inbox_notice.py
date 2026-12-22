"""E-mail quotidien aux propriétaires quand des photos attendent dans la boîte d'arrivée (homelab#472).

Galadriel décide et dépose dans la file (`mail.queue.enqueue`), la console rédige et envoie : rien de rédigé ni de lien
dans la table `mail`, seulement le nombre de photos et de lots.

- **Ce qui compte** : les photos prêtes de `Inbox.lots()` (sans lecture des images) ; les fichiers en cours de réception
  par Syncthing et ceux modifiés depuis moins de 30 s n'en font pas partie.
- **Pas de nouvel e-mail sans nouvelle arrivée** : l'e-mail porte en `ref` la date du dernier fichier arrivé (`ctime` :
  Syncthing garde la date de modification du téléphone, mais le renommage final change le `ctime`). Tant qu'elle ne
  bouge pas, personne n'est prévenu deux fois.
- **Au plus un par jour et par compte**, après l'heure réglée (`GALADRIEL_INBOX_NOTICE_HOUR`, 9 h), en heure locale
  (`TZ`), d'où un réveil toutes les 10 minutes plutôt qu'une heure fixe : un redémarrage ou un changement d'heure ne
  fait ni sauter ni doubler un jour.
- Sans SMTP réglé, rien n'est déposé (`enqueue`) : le jour où il l'est, l'e-mail part si des photos attendent encore.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select

from .db import Database
from .db.core import Mail, User, UserProfile
from .mail.queue import already_told, enqueue
from .mail.templates import INBOX_WAITING

log = logging.getLogger("galadriel.inbox_notice")

INTERVAL = 600.0  # secondes entre deux tours
MIN_GAP = timedelta(hours=20)  # jamais deux de ces e-mails à moins de 20 h pour un même compte


def local_zone() -> ZoneInfo:
    try:
        return ZoneInfo(os.environ.get("TZ") or "Europe/Paris")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Europe/Paris")


def notice_hour() -> int:
    try:
        return min(23, max(0, int(os.environ.get("GALADRIEL_INBOX_NOTICE_HOUR", "9"))))
    except ValueError:
        return 9


def waiting(instance) -> tuple[int, int, float] | None:
    """Photos prêtes, lots qui en ont, et `ctime` du dernier fichier arrivé ; None s'il n'y a rien."""
    photos = lots = 0
    newest = 0.0
    for lot in instance.inbox.lots(check=False):
        if not lot.photos:
            continue
        photos += lot.photos
        lots += 1
        for p in lot.ready:
            try:
                newest = max(newest, p.stat().st_ctime)
            except OSError:
                continue
    return (photos, lots, newest) if photos else None


class InboxNotifier:
    """Dans le serveur : un tour toutes les 10 minutes sur les instances ouvertes."""

    def __init__(
        self,
        core: Database,
        served: Callable[[], list],
        *,
        now: Callable[[], datetime] | None = None,
        hour: int | None = None,
        zone: ZoneInfo | None = None,
        interval: float = INTERVAL,
    ):
        self.core = core
        self.served = served  # () -> list[Instance]
        self.zone = zone or local_zone()
        self.now = now or (lambda: datetime.now(self.zone))
        self.hour = notice_hour() if hour is None else hour
        self.interval = interval
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="galadriel-inbox-notice", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                self.poll()
            except Exception:  # noqa: BLE001 - le tour suivant réessaie
                log.exception("notification de la boîte d'arrivée en erreur")

    def poll(self) -> int:
        """Un tour : dépose les e-mails dus ; renvoie leur nombre."""
        local = self.now().astimezone(self.zone)
        if local.hour < self.hour:
            return 0
        sent = 0
        for instance in self.served():
            if instance.frozen:  # sauvegarde en cours : au tour suivant
                continue
            try:
                found = waiting(instance)
            except OSError:
                log.exception("instance %s : boîte d'arrivée illisible", instance.id)
                continue
            if found is not None:
                sent += self._notify(instance.id, *found, local)
        return sent

    def _notify(self, instance_id: str, photos: int, lots: int, newest: float, local: datetime) -> int:
        ref = f"inbox:{int(newest)}"
        # les dates de la table `mail` sont en UTC sans fuseau
        utc = local.astimezone(UTC).replace(tzinfo=None)
        since = utc - MIN_GAP
        count = 0
        with self.core.session() as s:
            owners = list(
                s.scalars(
                    select(User).where(
                        User.instance_id == instance_id,
                        User.profile == UserProfile.OWNER,
                        User.notify_inbox.is_(True),
                        User.email.is_not(None),
                        User.password_hash.is_not(None),
                    )
                )
            )
            if not owners:
                return 0
            ids = {u.id for u in owners}
            told = already_told(s, INBOX_WAITING, ref, ids)
            recent = set(
                s.scalars(
                    select(Mail.user_id).where(
                        Mail.kind == INBOX_WAITING, Mail.user_id.in_(sorted(ids)), Mail.created_at > since
                    )
                )
            )
            for user in owners:
                if user.id in told or user.id in recent:
                    continue
                if enqueue(s, INBOX_WAITING, user, {"photos": photos, "lots": lots}, ref=ref, now=utc):
                    count += 1
        return count
