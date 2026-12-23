"""Mot de passe du propriétaire local (homelab#506), jamais en clair sur le disque.

Le lanceur crée le compte, remplace le mot de passe temporaire par un secret aléatoire et le garde ici pour se connecter
tout seul : sous Windows chiffré par DPAPI (lié à la session Windows de l'utilisateur), ailleurs en fichier 0600."""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path

IS_WIN = sys.platform == "win32"


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> tuple[_Blob, ctypes.Array]:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _dpapi(data: bytes, protect: bool) -> bytes:
    src, _keep = _blob(data)
    out = _Blob()
    fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
    args = (ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out))
    if not fn(*args):
        raise OSError("DPAPI : opération refusée")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def save(path: Path, secret: str) -> None:
    raw = secret.encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(_dpapi(raw, True) if IS_WIN else raw)
    if not IS_WIN:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def load(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        raw = path.read_bytes()
        return (_dpapi(raw, False) if IS_WIN else raw).decode("utf-8")
    except OSError:
        return None  # autre utilisateur Windows ou profil restauré : le lanceur redemandera le mot de passe
