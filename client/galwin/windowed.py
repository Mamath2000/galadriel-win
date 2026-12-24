"""GalWin installé (homelab#511) : lancé par `GalWin.exe` (pythonw), donc sans console. Journal à la place de la sortie,
erreurs dans une boîte de message, une seule fenêtre par dossier de données."""

from __future__ import annotations

import ctypes
import hashlib
import sys
from pathlib import Path

from common import IS_WIN, PACKAGED, rotate

ACTIVE = IS_WIN and sys.stdout is None
TITLE = "GalWin"
APP_MUTEX = "GalWin-App"  # connu de l'installeur (client/package/galwin.iss) : GalWin tourne encore
ERROR_ALREADY_EXISTS = 183
SW_RESTORE = 9
_held: list[int] = []  # mutex gardés jusqu'à la fin du processus


def log_to(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rotate(path)
    sys.stdout = sys.stderr = path.open("a", encoding="utf-8", errors="replace", buffering=1)


def tell(message: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, message, TITLE, 0x10)  # MB_ICONERROR


def _mutex(name: str) -> bool:
    """Prend le mutex ; False si un autre processus l'a déjà."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype = ctypes.c_void_p
    handle = k.CreateMutexW(None, False, name)
    taken = ctypes.get_last_error() == ERROR_ALREADY_EXISTS
    if handle:
        _held.append(handle)
    return not taken


def only_one(home: Path) -> bool:
    """Deux GalWin sur les mêmes données se gêneraient : le second montre la fenêtre du premier et s'arrête."""
    key = hashlib.sha256(str(home).lower().encode("utf-8")).hexdigest()[:16]
    if not _mutex(f"Local\\GalWin-{key}"):
        u = ctypes.windll.user32
        u.FindWindowW.restype = ctypes.c_void_p
        if win := u.FindWindowW(None, TITLE):
            u.ShowWindow(ctypes.c_void_p(win), SW_RESTORE)
            u.SetForegroundWindow(ctypes.c_void_p(win))
        return False
    if PACKAGED:
        _mutex(f"Local\\{APP_MUTEX}")
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("GalWin.App")
    return True
