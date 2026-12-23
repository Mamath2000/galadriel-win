"""Éléments communs aux scripts du POC GalWin (homelab#505) : emplacements et recherche des outils externes."""

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def find_root() -> Path:
    """Racine du dépôt (ou du zip du POC) : le premier dossier parent qui contient `server/pyproject.toml`."""
    for p in [HERE, *HERE.parents]:
        if (p / "server" / "pyproject.toml").is_file():
            return p
    raise SystemExit("Racine introuvable : server/pyproject.toml absent au-dessus de " + str(HERE))


ROOT = find_root()
SERVER = ROOT / "server"
TOOLS = ROOT / "tools"
IS_WIN = sys.platform == "win32"
# Own process group on Windows, so that `stop` can send Ctrl+Break to the child alone.
POPEN_GROUP = subprocess.CREATE_NEW_PROCESS_GROUP if IS_WIN else 0


def utf8_console() -> None:
    """Never die on an accent: replace what the console cannot encode (cp1252, cp850 when output is redirected)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def stop(proc: subprocess.Popen | None, timeout: float = 15) -> None:
    """Stop a child politely (Ctrl+Break on Windows, SIGTERM elsewhere: uvicorn and Syncthing then shut down
    cleanly), then kill it if it is still there after `timeout` seconds. The child needs `creationflags=POPEN_GROUP`."""
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.send_signal(signal.CTRL_BREAK_EVENT if IS_WIN else signal.SIGTERM)
        proc.wait(timeout)
    except (subprocess.TimeoutExpired, OSError):
        proc.kill()
        proc.wait(10)


LOG_LIMIT = 5 * 1024 * 1024  # au-delà, un journal est renommé en `.1` au lancement suivant (un seul ancien gardé)


def rotate(log: Path, limit: int = LOG_LIMIT) -> None:
    """Rotation simple d'un journal ouvert en ajout : trop gros, il devient `<nom>.1` (l'ancien `.1` est remplacé)."""
    try:
        if log.stat().st_size > limit:
            os.replace(log, log.with_name(log.name + ".1"))
    except OSError:
        pass  # absent, ou ouvert par un autre processus : on continue à écrire dedans


def static_dir() -> Path | None:
    """Front construit : `frontend/dist` (dépôt) ou `frontend-dist` (zip du POC)."""
    for p in (ROOT / "frontend" / "dist", ROOT / "frontend-dist"):
        if (p / "index.html").is_file():
            return p
    return None


def default_data() -> Path:
    if IS_WIN:
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "GalWin" / "data"
    return Path.home() / ".local" / "share" / "galwin" / "data"


def find_exiftool() -> str | None:
    cands = [
        os.environ.get("GALWIN_EXIFTOOL", ""),
        str(TOOLS / "exiftool" / "exiftool.exe"),
        str(TOOLS / "exiftool" / "exiftool"),
    ]
    for c in cands:
        if c and Path(c).is_file():
            return c
    return shutil.which("exiftool")


def find_syncthing() -> str | None:
    cands = [
        os.environ.get("GALWIN_SYNCTHING", ""),
        str(TOOLS / "syncthing" / "syncthing.exe"),
        str(TOOLS / "syncthing" / "syncthing"),
    ]
    for c in cands:
        if c and Path(c).is_file():
            return c
    return shutil.which("syncthing")


def env_with_tools(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Environnement des processus lancés : le backend appelle `exiftool` par son nom, il doit être dans le PATH."""
    env = dict(os.environ)
    ex = find_exiftool()
    if ex:
        env["PATH"] = str(Path(ex).parent) + os.pathsep + env.get("PATH", "")
    env["PYTHONUTF8"] = "1"
    env.update(extra or {})
    return env


def free_port(start: int = 0) -> int:
    """Premier port libre à partir de `start` (0 : n'importe lequel)."""
    for port in range(start, start + 50) if start else [0]:
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return s.getsockname()[1]
    raise SystemExit(f"Aucun port libre à partir de {start}")
