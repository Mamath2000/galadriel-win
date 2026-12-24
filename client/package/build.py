"""Paquet Windows de GalWin (homelab#511) : un dossier autonome, puis l'installeur.

    python client/package/build.py               # build/GalWin/ (Python 3.13 x64 demandé, comme celui embarqué)
    python client/package/build.py --installer   # puis build/GalWin-Setup-X.Y.Z.exe (Inno Setup 6)
    python client/package/build.py --lock        # refait requirements.txt d'après server/pyproject.toml

Contenu : Python « embeddable » de python.org, dépendances figées (`requirements.txt`), `server/app`, l'interface
construite (`npm run build` d'abord), le lanceur, exiftool et Syncthing (`versions.json`, empreintes vérifiées).
Pas de PyInstaller : le lanceur démarre `python -m uvicorn`, exactement comme dans le dépôt. `GalWin.exe` est le
`pythonw.exe` signé de Python sous un autre nom."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BUILD = ROOT / "build"
APP = BUILD / "GalWin"
CACHE = BUILD / "cache"
LOCK = HERE / "requirements.txt"
PTH = "python313.zip\n.\n..\\site-packages\n..\\server\n..\\client\\galwin\n"
RUNTIME = re.compile(r"\.data/data/((?:msvcp140|vcomp140|concrt140)[\w]*\.dll)$")
NOT_SHIPPED = {"smoke.py", "station_e2e.py"}  # et *_selftest.py : essais


def run(*args: object, **kw) -> None:
    subprocess.run([str(a) for a in args], check=True, **kw)


def fetch(name: str) -> bytes:
    """Un outil de `versions.json`, gardé dans build/cache ; empreinte vérifiée à chaque fois."""
    spec = json.loads((HERE / "versions.json").read_text(encoding="utf-8"))[name]
    cached = CACHE / f"{name}-{spec['version']}.zip"
    if cached.is_file() and hashlib.sha256(cached.read_bytes()).hexdigest() == spec["sha256"]:
        return cached.read_bytes()
    problems = []
    for url in spec["urls"]:
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers={"User-Agent": "galwin-build"}), timeout=120
            ) as r:
                data = r.read()
        except OSError as e:
            problems.append(f"{url} : {e}")
            continue
        if hashlib.sha256(data).hexdigest() == spec["sha256"]:
            CACHE.mkdir(parents=True, exist_ok=True)
            cached.write_bytes(data)
            return data
        problems.append(f"{url} : empreinte inattendue")
    raise SystemExit(f"{name} {spec['version']} non téléchargé :\n  " + "\n  ".join(problems))


def add_python() -> None:
    dest = APP / "python"
    zipfile.ZipFile(io.BytesIO(fetch("python"))).extractall(dest)
    (dest / "python313._pth").write_text(PTH, encoding="ascii")
    shutil.copy2(dest / "pythonw.exe", dest / "GalWin.exe")


def add_packages() -> None:
    wheels = CACHE / "wheels"
    wheels.mkdir(parents=True, exist_ok=True)
    pip = [sys.executable, "-m", "pip", "--disable-pip-version-check"]
    run(*pip, "wheel", "-q", "--no-deps", "--require-hashes", "-r", LOCK, "-w", wheels)
    wanted = {
        re.sub(r"[-_.]+", "_", line.split("==")[0]).lower() + "-" + line.split("==")[1].split()[0]
        for line in LOCK.read_text(encoding="utf-8").splitlines()
        if "==" in line
    }
    files = [w for w in wheels.glob("*.whl") if "-".join(w.name.split("-")[:2]).lower() in wanted]
    if len(files) != len(wanted):
        names = {"-".join(w.name.split("-")[:2]).lower() for w in files}
        raise SystemExit(f"roues manquantes : {sorted(wanted - names)}")
    runtime = [w for w in files if w.name.startswith("msvc_runtime-")]
    run(*pip, "install", "-q", "--no-deps", "--no-index", "--no-compile", "--target", APP / "site-packages",
        *(w for w in files if w not in runtime))  # fmt: skip
    shutil.rmtree(APP / "site-packages" / "bin", ignore_errors=True)
    # Bibliothèques C++ de Microsoft, dont rawpy et imagecodecs ont besoin et qu'un Windows neuf n'a pas : à côté de
    # python.exe, où Windows les cherche.
    with zipfile.ZipFile(runtime[0]) as z:
        for n in z.namelist():
            if m := RUNTIME.search(n):
                (APP / "python" / m[1]).write_bytes(z.read(n))


def add_app() -> None:
    web = ROOT / "frontend" / "dist"
    if not (web / "index.html").is_file():
        raise SystemExit("Interface non construite : npm ci && npm run build dans frontend/.")
    no_cache = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(ROOT / "server" / "app", APP / "server" / "app", ignore=no_cache)
    shutil.copy2(ROOT / "server" / "pyproject.toml", APP / "server")
    shutil.copytree(web, APP / "frontend" / "dist")
    client = APP / "client" / "galwin"
    client.mkdir(parents=True)
    for f in (ROOT / "client" / "galwin").glob("*.py"):
        if f.name not in NOT_SHIPPED and not f.name.endswith("_selftest.py"):
            shutil.copy2(f, client)
    shutil.copy2(ROOT / "LICENSE", APP / "LICENSE.txt")


def add_tools() -> None:
    exiftool = APP / "tools" / "exiftool"
    with zipfile.ZipFile(io.BytesIO(fetch("exiftool"))) as z:
        for n in z.namelist():
            rel = n.split("/", 1)[-1]
            if not rel or n.endswith("/"):
                continue
            target = exiftool / ("exiftool.exe" if rel.startswith("exiftool(-k)") else rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(n))
    syncthing = APP / "tools" / "syncthing"
    syncthing.mkdir(parents=True)
    with zipfile.ZipFile(io.BytesIO(fetch("syncthing"))) as z:
        for n in z.namelist():
            if n.rsplit("/", 1)[-1] in ("syncthing.exe", "LICENSE.txt", "AUTHORS.txt"):
                (syncthing / n.rsplit("/", 1)[-1]).write_bytes(z.read(n))


def add_icon() -> None:
    """Le logo de l'interface (frontend/src/App.tsx) : un cercle et un point."""
    from PIL import Image, ImageDraw

    n = 1024
    im = Image.new("RGBA", (n, n))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((0, 0, n - 1, n - 1), n // 5, fill="#0e1013")
    d.ellipse((n * 0.16, n * 0.16, n * 0.84, n * 0.84), outline="#e3b866", width=n // 14)
    d.ellipse((n * 0.37, n * 0.37, n * 0.63, n * 0.63), fill="#e3b866")
    im.resize((256, 256), Image.Resampling.LANCZOS).save(
        APP / "GalWin.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)]
    )


def check() -> None:
    """Le Python embarqué voit tout ce dont GalWin a besoin, et rien d'ailleurs."""
    python = APP / "python" / "python.exe"
    # empreinte plutôt que date : reste valable quelle que soit la date que l'installeur donne aux fichiers
    run(python, "-m", "compileall", "-q", "--invalidation-mode", "unchecked-hash",
        APP / "site-packages", APP / "server", APP / "client")  # fmt: skip
    code = (
        "import sys, pathlib, app.main, app.console.app, app.people.engine, cv2, rawpy, imagecodecs, webview, clr\n"
        "import imagecodecs; imagecodecs.jpegxl_version(); import launcher, common\n"
        "root = pathlib.Path(sys.argv[1]); assert common.PACKAGED and common.version()\n"
        "import config; assert config.default_home().name == 'GalWin', config.default_home()\n"
        "bad = [m.__name__ for m in list(sys.modules.values()) if getattr(m, '__file__', None) and m.__name__ != 'clr'"
        " and root not in pathlib.Path(m.__file__).resolve().parents]\n"
        "assert not bad, bad\n"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    run(python, "-c", code, APP.resolve(), env=env, cwd=BUILD)


def find_iscc() -> str:
    for p in (
        shutil.which("iscc"),
        Path(os.environ.get("ProgramFiles(x86)", "")) / "Inno Setup 6" / "ISCC.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
    ):
        if p and Path(p).is_file():
            return str(p)
    raise SystemExit("Inno Setup 6 introuvable (https://jrsoftware.org/isinfo.php).")


def lock() -> None:
    """Résout les dépendances de server/ et pywebview sur ce Python, et fige versions et empreintes."""
    report = BUILD / "lock.json"
    BUILD.mkdir(exist_ok=True)
    run(sys.executable, "-m", "pip", "install", "-q", "--dry-run", "--ignore-installed", "--report", report,
        ROOT / "server", "pywebview", "msvc-runtime")  # fmt: skip
    head = [line for line in LOCK.read_text(encoding="utf-8").splitlines() if line.startswith("#")]
    rows = [
        f"{i['metadata']['name']}=={i['metadata']['version']}"
        f" --hash=sha256:{i['download_info']['archive_info']['hashes']['sha256']}"
        for i in json.loads(report.read_text(encoding="utf-8"))["install"]
        if i["metadata"]["name"] != "galadriel"
    ]
    LOCK.write_text("\n".join([*head, "", *sorted(rows, key=str.lower)]) + "\n", encoding="utf-8", newline="\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--installer", action="store_true", help="construit aussi l'installeur (Inno Setup 6)")
    ap.add_argument("--lock", action="store_true", help="refait requirements.txt, sans rien construire")
    a = ap.parse_args()
    if sys.platform != "win32" or sys.version_info[:2] != (3, 13) or sys.maxsize < 2**32:
        raise SystemExit("À lancer sous Windows avec Python 3.13 x64 (la version embarquée).")
    if a.lock:
        lock()
        return 0
    with (ROOT / "server" / "pyproject.toml").open("rb") as f:
        version = tomllib.load(f)["project"]["version"]
    if APP.exists():
        shutil.rmtree(APP)
    APP.mkdir(parents=True)
    for step in (add_python, add_packages, add_app, add_tools, add_icon, check):
        print(f"== {step.__name__}", flush=True)
        step()
    size = sum(f.stat().st_size for f in APP.rglob("*") if f.is_file())
    print(f"GalWin {version} : {APP} ({size / 1e6:.0f} Mo)", flush=True)
    if a.installer:
        run(find_iscc(), "/Qp", f"/DVersion={version}", f"/DApp={APP}", f"/O{BUILD}", HERE / "galwin.iss")
        print(f"Installeur : {BUILD / f'GalWin-Setup-{version}.exe'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
