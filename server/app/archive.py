"""Réception de l'archive envoyée par GalWin (homelab#507) : originaux, RAW et JSON sous
`archive/<lot>/<exécution>/`.

**Archive additive** : un fichier présent n'est jamais écrasé ni supprimé ; un nom déjà pris par un autre contenu est
signalé. Routes du niveau `station` (jeton du poste, ou session du propriétaire). Le contrat côté client est en tête de
`client/galwin/archive_sync.py`.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from . import fsutil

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


def create_router(archive: Path) -> APIRouter:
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

    return router
