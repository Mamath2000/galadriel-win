"""Essai de bout en bout de G2 (homelab#506) dans des dossiers temporaires : jamais la vraie bibliothèque.

    python client/galwin/smoke.py [--app DOSSIER]

`--app` : essaie un GalWin empaqueté ou installé (homelab#511) avec son propre Python, puis son lancement sans console.
Lance le lanceur sans fenêtre, vérifie la création du compte, la connexion automatique avec le secret gardé, la
bibliothèque redirigée, puis l'arrêt propre ; relance et vérifie que le compte est repris sans mot de passe."""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from common import IS_WIN, POPEN_GROUP, stop

HERE = Path(__file__).resolve().parent
LAUNCH = [sys.executable, str(HERE / "launcher.py")]


def start(home: Path, *extra: str) -> tuple[subprocess.Popen, str]:
    p = subprocess.Popen(
        [*LAUNCH, "--home", str(home), "--headless", *extra],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        creationflags=POPEN_GROUP,
    )
    lines: list[str] = []
    for line in p.stdout:  # type: ignore[union-attr]
        lines.append(line)
        if found := re.search(r"GalWin : (http://\S+)", line):
            return p, found.group(1)
    raise SystemExit("le lanceur s'est arrêté :\n" + "".join(lines)[-1500:])


def get(opener, url: str) -> dict:
    with opener.open(url, timeout=15) as r:
        return json.loads(r.read())


def login(url: str, home: Path) -> dict:
    from config import Config  # noqa: F401  (même dossier)
    from credentials import load

    password = load(home / "owner.secret")
    assert password, "owner.secret absent : le mot de passe n'a pas été gardé"
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    req = urllib.request.Request(
        url + "api/auth/login",
        json.dumps({"username": "proprietaire", "password": password}).encode(),
        {"Content-Type": "application/json"},
    )
    with opener.open(req, timeout=15) as r:
        user = json.loads(r.read())
    assert not user.get("must_change_password"), "le mot de passe temporaire n'a pas été remplacé"
    assert get(opener, url + "api/auth/status")["authenticated"]
    return user


# Run by GalWin.exe (no console): the child must get Ctrl+Break and end by itself, not be killed.
STOP_CHECK = """
import pathlib, subprocess, sys, time
import common
out = pathlib.Path(sys.argv[1])
child = "import signal,sys,time,pathlib;signal.signal(signal.SIGBREAK,lambda *_:sys.exit(7));"
child += "pathlib.Path(sys.argv[1]).touch();[time.sleep(0.1) for _ in range(600)]"
ready = out.with_suffix(".ready")
p = subprocess.Popen([common.PYTHON, "-c", child, str(ready)], creationflags=common.POPEN_GROUP)
while not ready.exists() and p.poll() is None:
    time.sleep(0.1)
common.stop(p)
out.write_text(f"{sys.stdout is None} {common.HAS_CONSOLE} {p.returncode}")
"""


def windowed(app: Path) -> None:
    """Le paquet lancé comme par son raccourci : `GalWin.exe`, sans console."""
    exe = app / "python" / "GalWin.exe"
    with tempfile.TemporaryDirectory(prefix="galwin-smoke-") as tmp:
        out = Path(tmp) / "stop.txt"
        subprocess.run([str(exe), "-c", STOP_CHECK, str(out)], check=True, timeout=60)
        assert out.read_text() == "True False 7", out.read_text()
        print("OK sans console : les processus lancés s'arrêtent proprement")
        home = Path(tmp) / "home"
        log = home / "launcher.log"
        args = ["--home", str(home), "--library", str(Path(tmp) / "Photos"), "--headless"]
        p = subprocess.Popen([str(exe), LAUNCH[1], *args])
        try:
            for _ in range(240):
                text = log.read_text(encoding="utf-8") if log.is_file() else ""
                if (found := re.search(r"GalWin : (http://\S+)", text)) or p.poll() is not None:
                    break
                time.sleep(0.25)
            assert found, f"GalWin.exe n'a pas démarré :\n{text}"
            login(found[1], home)
            print("OK sans console : moteur lancé, journal dans launcher.log")
        finally:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, check=False)
            p.wait(20)
            time.sleep(1)  # fichiers rendus par Windows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", type=Path, help="dossier d'un GalWin empaqueté ou installé")
    app = ap.parse_args().app
    if app:
        app = app.resolve()
        LAUNCH[:] = [str(app / "python" / "python.exe"), str(app / "client" / "galwin" / "launcher.py")]
    with tempfile.TemporaryDirectory(prefix="galwin-smoke-") as tmp:
        home, lib = Path(tmp) / "home", Path(tmp) / "Photos"
        p, url = start(home, "--library", str(lib))
        try:
            login(url, home)
            print("OK premier lancement : compte créé, mot de passe remplacé et gardé, connexion")
            assert lib.is_dir(), "bibliothèque redirigée non créée"
            assert not (home / "data" / "instances" / "galwin" / "library" / "x").exists()
            cfg = json.loads((home / "config.json").read_text(encoding="utf-8"))
            assert cfg["library"] == str(lib.resolve()), cfg
            print("OK bibliothèque configurable :", lib)
        finally:
            stop(p)
        assert p.poll() is not None
        print("OK arrêt propre, code", p.returncode)
        p, url = start(home)  # sans --library : repris de config.json
        try:
            login(url, home)
            print("OK relance : connexion avec le secret gardé, sans question")
        finally:
            stop(p)
        (home / "owner.secret").unlink()  # perdu (ou illisible : autre session Windows)
        p, url = start(home)
        try:
            login(url, home)
            print("OK owner.secret perdu : mot de passe local refait et gardé, sans question")
        finally:
            stop(p)
    if app:
        windowed(app)
    print("\nG2 : smoke OK" + ("" if IS_WIN else " (hors Windows : DPAPI non exercé)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
