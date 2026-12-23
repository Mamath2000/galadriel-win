"""Réception de l'archive envoyée par GalWin (homelab#507) : originaux, RAW et JSON sous `archive/<lot>/`, puis purge
de la boîte d'arrivée.

**Archive additive** : un fichier présent n'est jamais écrasé ni supprimé ; un nom déjà pris par un autre contenu est
signalé. La purge n'ôte de la boîte d'arrivée qu'un fichier dont la copie, désignée par le PC, est dans l'archive.
Le contrat côté client est en tête de `client/galwin/archive_sync.py`.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import threading
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from . import fsutil
from .auth.api import CurrentUser

BATCH = 200  # fichiers par vérification (le client n'en envoie pas plus)
MAX_PATH = 1000  # caractères
MAX_NAME = 255  # octets d'un segment (limite des systèmes de fichiers)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_BLOCK = 1 << 20


class Wanted(BaseModel):
    path: str
    size: int = Field(ge=0)
    sha256: str = Field(max_length=64)


class Check(BaseModel):
    files: list[Wanted] = Field(max_length=BATCH)


class Release(BaseModel):
    path: str  # dans la boîte d'arrivée de l'instance
    archive_path: str  # sa copie dans l'archive
    size: int = Field(ge=0)
    sha256: str = Field(max_length=64)


class Releases(BaseModel):
    files: list[Release] = Field(max_length=BATCH)


def archive_path(root: Path, rel: str) -> Path:
    """`lot/fichier` reçu du client → chemin sous `root` ; 400 pour tout ce qui pourrait en sortir."""
    parts = rel.split("/")
    try:
        valid = (
            0 < len(rel) <= MAX_PATH
            and "\\" not in rel
            and not _CONTROL.search(rel)
            and all(p not in ("", ".", "..") and len(p.encode("utf-8")) <= MAX_NAME for p in parts)
        )
    except UnicodeEncodeError:  # demi-paire de substitution venue d'un JSON
        valid = False
    if not valid:
        raise HTTPException(400, "chemin d'archive invalide")
    return root.joinpath(*parts)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(_BLOCK):
            h.update(block)
    return h.hexdigest()


def _same(path: Path, size: int, sha: str) -> bool:
    """La taille d'abord : l'empreinte n'est calculée que si elle concorde."""
    return path.is_file() and path.stat().st_size == size and _sha256(path) == sha


def _publish(tmp: Path, dest: Path) -> None:
    """Donne son nom au fichier reçu sans jamais écraser : lien dur (le temporaire est retiré par l'appelant), repli sur
    un renommage vérifié pour un système de fichiers sans liens durs. `FileExistsError` si le nom est pris."""
    try:
        os.link(tmp, dest)
    except FileExistsError:
        raise
    except OSError:
        if os.path.lexists(dest):
            raise FileExistsError(dest) from None
        fsutil.rename(tmp, dest)


def _flush(f) -> None:
    f.flush()
    os.fsync(f.fileno())


def _stored(root: Path, rel: str) -> Path | None:
    """Fichier désigné sous `root`, ou None si le chemin n'est pas acceptable pour la purge : invalide, caché (marqueur
    et temporaires de Syncthing, envois en cours) ou sorti de `root` par un lien symbolique."""
    try:
        path = archive_path(root, rel)
    except HTTPException:
        return None
    if any(part.startswith(".") for part in rel.split("/")):
        return None
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        return None
    return path


def _release(inbox: Path, archive: Path, item: Release) -> str | None:
    """Retire `item` de la boîte d'arrivée ; rend la raison s'il est laissé en place. Le dossier reste : Syncthing en a
    besoin."""
    source, copy = _stored(inbox, item.path), _stored(archive, item.archive_path)
    if source is None or copy is None:
        return "invalid_path"
    if not source.is_file():
        return "not_in_inbox"
    sha = item.sha256.lower()
    before = source.stat()
    if not _same(source, item.size, sha):
        return "inbox_differs"
    if not copy.is_file():
        return "not_archived"
    if not _same(copy, item.size, sha):
        return "archive_differs"
    now = source.stat()  # remplacé par Syncthing pendant le calcul des empreintes : on n'y touche pas
    if (now.st_ino, now.st_size, now.st_mtime_ns) != (before.st_ino, before.st_size, before.st_mtime_ns):
        return "inbox_differs"
    try:
        fsutil.unlink(source)
    except OSError:
        return "delete_failed"
    return None


def create_router(archive: Path, inbox: Path, inbox_lock: threading.Lock, log: Callable[[str, str], None]) -> APIRouter:
    router = APIRouter(prefix="/api/archive")

    @router.post("/check")
    def check(body: Check):
        """Parmi les fichiers annoncés : ceux qui manquent, et ceux dont le nom porte un autre contenu."""
        missing, conflict = [], []
        for wanted in body.files:
            path = archive_path(archive, wanted.path)
            if not os.path.lexists(path):
                missing.append(wanted.path)
            elif not _same(path, wanted.size, wanted.sha256.lower()):
                conflict.append(wanted.path)
        return {"missing": missing, "conflict": conflict}

    @router.put("/files", status_code=201)
    async def put_file(
        request: Request,
        response: Response,
        path: str = Query(""),
        x_sha256: str = Header(""),
    ):
        """Reçoit un fichier en flux. 201 créé, 200 déjà là, 409 autre contenu sous ce nom, 422 empreinte fausse."""
        dest = archive_path(archive, path)
        sha = x_sha256.lower()
        if not _SHA256.fullmatch(sha):
            raise HTTPException(400, "en-tête X-Sha256 absent ou invalide")
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
        except (FileExistsError, NotADirectoryError):  # un fichier porte le nom d'un dossier
            raise HTTPException(409, "un autre contenu existe sous ce nom") from None

        tmp = dest.parent / f".upload-{secrets.token_hex(8)}.part"
        try:
            digest, size = hashlib.sha256(), 0
            with tmp.open("xb") as f:
                async for chunk in request.stream():
                    digest.update(chunk)
                    size += len(chunk)
                    await run_in_threadpool(f.write, chunk)
                await run_in_threadpool(_flush, f)
            if digest.hexdigest() != sha:
                raise HTTPException(422, "empreinte SHA-256 différente du contenu reçu")
            try:
                await run_in_threadpool(_publish, tmp, dest)
            except FileExistsError:
                if not await run_in_threadpool(_same, dest, size, sha):
                    raise HTTPException(409, "un autre contenu existe sous ce nom") from None
                response.status_code = 200
        finally:
            fsutil.unlink(tmp, missing_ok=True)
        return {"path": path}

    @router.post("/release")
    def release(body: Releases, user: CurrentUser):
        """Purge de la boîte d'arrivée des fichiers que l'archive détient."""
        released, kept = [], []
        with inbox_lock:  # pas pendant une analyse, qui déplace ces mêmes fichiers
            for item in body.files:
                reason = _release(inbox, archive, item)
                if reason is None:
                    released.append(item.path)
                else:
                    kept.append({"path": item.path, "reason": reason})
        if released:
            log(user.username, f"{len(released)} fichier(s) archivé(s) retiré(s) de la boîte d'arrivée")
        return {"released": released, "kept": kept}

    return router
