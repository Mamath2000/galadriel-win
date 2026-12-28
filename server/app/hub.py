"""Plusieurs instances étanches dans un même processus (homelab#459).

Chaque instance a **sa propre application** (`instance_app.create_instance_app`) : ses routes ne connaissent que ses
objets (base, dossiers, verrous, comptes), il n'y a donc rien à filtrer ni à oublier dans une route. `Hub` les ouvre et
les garde ; `InstanceRoute` aiguille chaque requête vers la bonne :

- `/api/shared/<partage>/*` : l'instance qui possède le partage, quel que soit le compte connecté ; un compte d'une
  autre instance y est transmis comme visiteur (`request.state.visitor`), que seul un partage nommé fait entrer ;
- tout autre `/api/*` : l'instance du compte de la session ; sans session, celle que nomme le jeton du poste GalWin
  (`galwin.<instance>.<secret>`, homelab#507), dont la garde de l'instance vérifie seule la validité.

L'aiguillage ne donne aucun droit : l'application de l'instance vérifie elle-même la session et le profil
(`auth.api.guard`), avec un service de comptes qui ne connaît que les siens.

`Bridge` est le seul pont entre instances, celui des partages (homelab#461) : la liste « Partagés avec moi » de toutes
les instances, et la copie de photos d'un partage dans la boîte d'arrivée d'un autre propriétaire.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.routing import BaseRoute, Match
from starlette.types import Receive, Scope, Send

from . import server_settings
from .atelier.transfer import TransferLoop
from .audit import record
from .auth.api import bearer, read_session
from .auth.limits import Attempts
from .auth.passwords import random_token
from .auth.service import Accounts, AuthService
from .auth.twofactor import TwoFactor
from .auth.vault import Vault
from .backup import FreezeWatcher
from .config import Settings
from .db import Database
from .db.core import User
from .inbox_notice import InboxNotifier
from .instance import Instance
from .instance_app import create_instance_app
from .library.job import ScanSlots
from .registry import Registry
from .shares import Shares
from .sync.requests import request_reconcile, token_instance

log = logging.getLogger("galadriel.hub")

RETRY_AFTER = 10.0  # secondes avant de retenter l'ouverture d'une instance en panne
_SHARED = "/api/shared/"
_SHARE_UID = re.compile(r"^[0-9a-f]{16}$")


@dataclass(frozen=True)
class Served:
    """Une instance ouverte et ce qui la sert."""

    instance: Instance
    auth: AuthService
    shares: Shares
    app: FastAPI
    created_at: datetime  # de l'enregistrement : un identifiant supprimé puis recréé est une autre instance


class Hub:
    def __init__(self, core: Database, geo: Database, settings: Settings, vault: Vault | None = None):
        self.core, self.geo, self.settings, self.vault = core, geo, settings, vault
        # Communs aux services de comptes, celui de la connexion et celui de chaque instance : un essai de mot de passe
        # ou de code compte partout (homelab#419).
        self.account_options = {
            "idle_hours": settings.session_idle_hours,
            "max_days": settings.session_max_days,
            "local": settings.editor,
            "attempts": Attempts(),
            "journal": self.journal,
        }
        self._journal_later = ThreadPoolExecutor(1, thread_name_prefix="journal")
        self.registry = Registry(core, settings.roots)
        self.scan_slots = ScanSlots(
            lambda: server_settings.read(core).max_scans
        )  # plafond commun à toutes les instances
        self._served: dict[str, Served] = {}
        self._failed: dict[str, float] = {}  # instance en panne -> date du dernier essai
        self._opening = threading.Lock()
        self._share_owner: dict[str, str] = {}  # partage -> instance ; ne change jamais (identifiants aléatoires)
        # Gel pour la sauvegarde (homelab#462) : seulement les instances déjà ouvertes, jamais une réouverture.
        self.freezer = FreezeWatcher(lambda: [served.instance for served in list(self._served.values())])
        # E-mail quotidien aux propriétaires quand des photos attendent (homelab#472).
        self.notifier = InboxNotifier(
            core,
            lambda: [s.instance for i, s in list(self._served.items()) if self.registry.is_open(i)],
        )
        # Boîte d'arrivée déplacée dans l'atelier partagé avec le PC GalWin, pour les instances qui en ont un (#507).
        self.transfers = TransferLoop(
            core, lambda: [s.instance for i, s in list(self._served.items()) if self.registry.is_open(i)]
        )

    def journal(self, user: User, summary: str, later: bool = False) -> None:
        """Événement de connexion d'un compte, au journal de son instance. Jamais de code, de jeton ni d'identifiant
        inconnu dans `summary`."""

        def write() -> None:
            served = self.get(user.instance_id)
            if served is not None:
                record(served.instance.db, user.username, "account", summary)

        if later:
            self._journal_later.submit(write)
        else:
            write()

    def open_all(self) -> None:
        """Au démarrage : bases migrées et opérations interrompues défaites. Une instance en panne n'empêche pas les
        autres de servir."""
        for item in self.registry.list():
            self.get(item.id)

    def get(self, instance_id: str) -> Served | None:
        """L'instance, ouverte au besoin (la console peut en créer à tout moment) ; None si elle est inconnue,
        désactivée ou en panne. Le registre est relu à chaque fois : la console agit sans redémarrage."""
        record = self.registry.get(instance_id)
        if record is None or record.disabled_at is not None:
            self._close(instance_id)
            return None
        served = self._served.get(instance_id)
        if served is not None:
            if served.created_at == record.created_at:
                return served
            self._close(instance_id)
        with self._opening:
            served = self._served.get(instance_id)
            if served is not None:
                return served
            if time.monotonic() - self._failed.get(instance_id, float("-inf")) < RETRY_AFTER:
                return None
            try:
                served = self._open(instance_id, record.created_at)
            except Exception:  # noqa: BLE001 - base illisible, disque absent… : les autres instances continuent
                log.exception("instance %r en panne : elle ne peut pas être ouverte", instance_id)
                self._failed[instance_id] = time.monotonic()
                return None
            self._failed.pop(instance_id, None)
            self._served[instance_id] = served
            return served

    def _close(self, instance_id: str) -> None:
        with self._opening:
            served = self._served.pop(instance_id, None)
        if served is not None:
            served.instance.close()

    def _open(self, instance_id: str, created_at: datetime) -> Served:
        base = self.registry.paths(instance_id).root
        if not base.is_dir():  # disque absent ? ne surtout pas repartir d'une instance vide
            raise FileNotFoundError(f"dossier de l'instance absent : {base}")
        archive = self.registry.paths(instance_id).archive
        if self.settings.archives is not None and not archive.is_dir():  # de même pour le disque des archives
            raise FileNotFoundError(f"archive de l'instance absente : {archive}")
        instance = Instance.open(
            self.settings.roots,
            instance_id,
            trash_days=self.settings.trash_expiry,
            scan_slots=self.scan_slots,
            models=self.settings.models,
        )
        try:
            instance.recover()  # une opération interrompue par un arrêt est défaite
            auth = AuthService(
                self.core,
                instance_id,
                # un compte supprimé disparaît des partages de toutes les instances, et de la synchro du téléphone
                forget=lambda user_id, i=instance_id: self.forget_user(user_id, i),
                **self.account_options,
            )
            shares = Shares(instance.db, auth, self.settings, Bridge(self, instance_id))
            two_factor = TwoFactor(auth, self.vault)
            app = create_instance_app(instance, auth, shares, self.geo, self.settings, two_factor)
        except BaseException:
            instance.close()
            raise
        return Served(instance, auth, shares, app, created_at)

    def all(self) -> list[Served]:
        """Les instances du registre qui peuvent servir."""
        found = (self.get(record.id) for record in self.registry.list())
        return [served for served in found if served is not None]

    def owner_of_share(self, uid: str) -> Served | None:
        """L'instance qui possède ce partage. Cherché dans chaque base une fois, puis retenu : un partage ne change pas
        d'instance, et un partage révoqué est refusé par la sienne."""
        if not _SHARE_UID.match(uid):
            return None
        known = self._share_owner.get(uid)
        if known is not None:
            return self.get(known)
        for served in self.all():
            if served.shares.exists(uid):
                self._share_owner[uid] = served.instance.id
                return served
        return None

    def forget_user(self, user_id: int, instance_id: str | None = None) -> None:
        for served in self.all():
            served.instance.forget_user(user_id)
        if instance_id is not None:
            # ses téléphones et dossiers ont disparu avec le compte (clés étrangères) : la console les retire
            with self.core.session() as s:
                request_reconcile(s, instance_id, f"compte n° {user_id} supprimé")

    def dispose(self) -> None:
        self.freezer.stop()
        self.notifier.stop()
        self.transfers.stop()
        self._journal_later.shutdown(wait=True)
        for served in self._served.values():
            served.instance.close()
        self._served.clear()


_LOT_UNSAFE = re.compile(r'[\x00-\x1f/\\:*?"<>|]+')


def lot_name(label: str, today: date | None = None) -> str:
    """Nom du lot déposé dans la boîte d'arrivée : `AAAA-MM-JJ - <nom du partage>`, sans séparateur de chemin."""
    clean = " ".join(_LOT_UNSAFE.sub(" ", label).split()).strip(" .")[:80] or "Partage"
    return f"{(today or date.today()).isoformat()} - {clean}"


class Bridge:
    """Ce qu'une instance peut demander aux autres, et seulement pour un partage (homelab#461)."""

    def __init__(self, hub: Hub, instance_id: str):
        self.hub, self.instance_id = hub, instance_id

    def received(self, user) -> list[dict]:
        """« Partagés avec moi » : les partages ouverts à ce compte dans toutes les instances. `instance` : nom de
        l'instance d'origine, None pour celle du compte."""
        names = {r.id: r.name for r in self.hub.registry.list()}
        out = []
        for served in self.hub.all():
            here = served.instance.id == user.instance_id
            for item in served.shares.received_by(user):
                out.append({**item, "instance": None if here else names.get(served.instance.id, served.instance.id)})
        return sorted(out, key=lambda x: (x["instance"] is not None, (x["name"] or "").lower()))

    def deliver(self, user, label: str, files: list[tuple[str, Path]]) -> dict:
        """Copie `files` (nom, fichier) dans un nouveau lot de la boîte d'arrivée de l'instance du compte. Le lot
        n'apparaît qu'une fois complet (dossier caché, puis renommé) ; jamais d'écrasement."""
        if user.instance_id == self.instance_id:
            raise HTTPException(409, "ces photos sont déjà dans votre bibliothèque")
        target = self.hub.get(user.instance_id)
        if target is None:
            raise HTTPException(503, "instance_unavailable")
        if target.instance.frozen:
            raise HTTPException(503, "backup_in_progress", headers={"Retry-After": "120"})
        inbox = target.instance.paths.inbox
        inbox.mkdir(parents=True, exist_ok=True)
        work = inbox / f".import-{random_token(8)}"
        work.mkdir()
        try:
            used: set[str] = set()
            for name, src in files:
                stem, dot, ext = name.rpartition(".")
                base, ext = (stem, f".{ext}") if dot else (name, "")
                final, n = name, 1
                while final.lower() in used:
                    n += 1
                    final = f"{base} ({n}){ext}"
                used.add(final.lower())
                shutil.copyfile(src, work / final)
            name = lot_name(label)
            dest, n = inbox / name, 1
            while dest.exists():
                n += 1
                dest = inbox / f"{name} ({n})"
            os.rename(work, dest)
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
        record(
            target.instance.db,
            user.username,
            "share",
            f"{len(files)} photo(s) reçue(s) du partage « {label} » dans la boîte d'arrivée : « {dest.name} »",
        )
        return {"lot": dest.name, "photos": len(files)}


class InstanceRoute(BaseRoute):
    """Tout ce que l'application frontale ne traite pas elle-même sous `/api/` part, tel quel, à une instance."""

    def __init__(self, hub: Hub, accounts: Accounts, settings: Settings):
        self.hub, self.accounts, self.settings = hub, accounts, settings

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        if scope["type"] == "http" and scope["path"].startswith("/api/"):
            return Match.FULL, {}
        return Match.NONE, {}

    def target(self, request: Request) -> FastAPI:
        path = request.scope["path"]
        if path.startswith(_SHARED):
            served = self.hub.owner_of_share(path[len(_SHARED) :].split("/", 1)[0])
            if served is None:
                raise HTTPException(404, "partage introuvable")
            # Le compte connecté, quelle que soit son instance : la garde de l'instance du partage ne reconnaît que
            # les siens, un compte d'ailleurs n'y entre que s'il est nommé dans le partage (homelab#461).
            seen = read_session(self.accounts, self.settings, request)
            if seen is not None and seen[0].instance_id != served.instance.id:
                request.state.visitor = seen
            return served.app
        # lecture seule : c'est la garde de l'instance qui authentifie et compte l'utilisation de la session
        found = read_session(self.accounts, self.settings, request, touch=False)
        if found is None:
            # jeton du poste GalWin : il désigne son instance, qui le vérifie ; inconnue ou fermée, même réponse
            served = self.hub.get(instance_id) if (instance_id := token_instance(bearer(request))) else None
            if served is None:
                raise HTTPException(401, "unauthorized")
            return served.app
        served = self.hub.get(found[0].instance_id)
        if served is None:
            raise HTTPException(503, "instance_unavailable")
        return served.app

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        app = await run_in_threadpool(self.target, Request(scope))
        await app(scope, receive, send)
