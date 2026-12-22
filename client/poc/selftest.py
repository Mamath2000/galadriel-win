"""Test de compatibilité Windows du backend Galadriel, de la WebView2 et de Syncthing (POC GalWin, homelab#505).

    python client/poc/selftest.py [--workdir DOSSIER] [--keep]

Chaque vérification dit OK, ATTENTION (comportement différent de Linux, à connaître), ECHEC ou IGNORE (outil absent).
Le résultat est écrit dans `selftest-report.json` et le journal du serveur dans `selftest-server.log` : ce sont ces
deux fichiers qu'il faut renvoyer.
Ne touche à rien hors du dossier de travail (un dossier temporaire par défaut).
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import platform
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request
import uuid
from pathlib import Path

from common import (
    IS_WIN,
    POPEN_GROUP,
    SERVER,
    env_with_tools,
    find_exiftool,
    find_syncthing,
    free_port,
    static_dir,
    stop,
    utf8_console,
)

REPORT: list[dict] = []


class Skip(Exception):
    pass


class Warn(Exception):
    pass


def check(name: str):
    def deco(fn):
        t = time.time()
        try:
            detail, status = fn(), "OK"
        except Skip as e:
            detail, status = str(e), "IGNORE"
        except Warn as e:
            detail, status = str(e), "ATTENTION"
        except Exception as e:  # noqa: BLE001
            detail, status = f"{type(e).__name__}: {e}", "ECHEC"
            traceback.print_exc(limit=3)
        REPORT.append(
            {
                "check": name,
                "status": status,
                "detail": detail if isinstance(detail, str) else str(detail),
                "seconds": round(time.time() - t, 2),
            }
        )
        print(f"[{status:9}] {name:28} {REPORT[-1]['detail'][:150]}", flush=True)
        return fn

    return deco


def run(
    args: list[str], env: dict | None = None, timeout: int = 180, cwd: Path | None = None
) -> subprocess.CompletedProcess:
    return subprocess.run(
        args,
        env=env or env_with_tools(),
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        encoding="utf-8",
        errors="replace",
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir", type=Path)
    ap.add_argument("--keep", action="store_true", help="garde le dossier de travail")
    a = ap.parse_args()
    utf8_console()
    work = Path(a.workdir or tempfile.mkdtemp(prefix="galwin-selftest-"))
    work.mkdir(parents=True, exist_ok=True)
    data = work / "data"
    env = env_with_tools({"GALADRIEL_DATA": str(data)})
    print(f"Dossier de travail : {work}\n")

    @check("plateforme")
    def _():
        return f"{platform.platform()} / Python {platform.python_version()} / {platform.machine()}"

    @check("paquets Python")
    def _():
        missing, versions = [], []
        for m in [
            "PIL",
            "numpy",
            "cv2",
            "rawpy",
            "imagecodecs",
            "tifffile",
            "sqlalchemy",
            "alembic",
            "fastapi",
            "uvicorn",
        ]:
            try:
                versions.append(f"{m} {getattr(importlib.import_module(m), '__version__', '?')}")
            except Exception as e:  # noqa: BLE001
                missing.append(f"{m} ({e})")
        if missing:
            raise RuntimeError("absents : " + ", ".join(missing))
        return ", ".join(versions)

    @check("backend importable")
    def _():
        sys.path.insert(0, str(SERVER))
        importlib.import_module("app.main")
        importlib.import_module("app.library.scanner")
        return "app.main et app.library.scanner importés"

    @check("WebView2 (runtime)")
    def _():
        if not IS_WIN:
            raise Skip("Windows seulement")
        import winreg

        guid = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
        for hive, path in [
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{guid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{guid}"),
            (winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\EdgeUpdate\Clients\{guid}"),
        ]:
            try:
                with winreg.OpenKey(hive, path) as k:
                    return "version " + winreg.QueryValueEx(k, "pv")[0]
            except OSError:
                continue
        raise RuntimeError(
            "runtime WebView2 introuvable (à installer : developer.microsoft.com/microsoft-edge/webview2)"
        )

    @check("pywebview")
    def _():
        try:
            import webview  # noqa: F401
        except ImportError:
            raise Skip("pywebview non installé (pip install pywebview) : le lanceur ouvrira le navigateur") from None
        return "pywebview " + getattr(sys.modules["webview"], "__version__", "?")

    @check("exiftool")
    def _():
        ex = find_exiftool()
        if not ex:
            raise Skip("exiftool absent (python poc/fetch_tools.py)")
        r = run([ex, "-ver"])
        if r.returncode:
            raise RuntimeError(r.stderr.strip())
        return f"{r.stdout.strip()} ({ex})"

    @check("exiftool unicode")
    def _():
        ex = find_exiftool()
        if not ex:
            raise Skip("exiftool absent")
        from PIL import Image

        sys.path.insert(0, str(SERVER))
        from app.library.exiftool import ExifTool

        # Same path as a real export: the file name and the written values go through exiftool's stdin as UTF-8.
        d = work / "unicode"
        d.mkdir(exist_ok=True)
        f = d / "Noël été 日本語 #1.jpg"
        Image.new("RGB", (32, 24), "gray").save(f, "JPEG")
        desc, kw = "Fête à Noël, 日本語 – été", "Évian"
        with ExifTool(ex) as et:
            out = et.run(
                [
                    "-overwrite_original",
                    "-EXIF:DateTimeOriginal=1985:12:25 10:00:00",
                    f"-XMP:Description={desc}",
                    f"-IPTC:Keywords={kw}",
                    str(f),
                ]
            )
            meta = et.read([f])[0]
            raw = et.run(["-json", "-G", "-XMP:Description", "-IPTC:Keywords", str(f)])
        got = (meta.get("XMP:Description"), meta.get("IPTC:Keywords"))
        if not meta or got != (desc, kw):
            raise RuntimeError(
                f"écriture : {out[:200]!r} ; lecture brute : {raw[:300]!r} ; "
                f"relecture : {got!r} (attendu {(desc, kw)!r})"
            )
        return "nom et valeurs accentués / CJK relus à l'identique"

    fs = work / "fs"
    fs.mkdir(exist_ok=True)

    @check("lien dur (os.link)")
    def _():
        a_, b_ = fs / "a.txt", fs / "b.txt"
        a_.write_text("x")
        os.link(a_, b_, follow_symlinks=False)  # l'appel exact de library/ops.py
        assert a_.stat().st_ino == b_.stat().st_ino and b_.stat().st_nlink == 2, "pas le même fichier"
        a_.unlink()
        assert b_.read_text() == "x"
        return "lien dur puis suppression de l'origine : OK"

    @check("renommer sur existant")
    def _():
        s_, d_ = fs / "src.txt", fs / "dst.txt"
        s_.write_text("s")
        d_.write_text("d")
        try:
            os.rename(s_, d_)
        except FileExistsError:
            return "os.rename refuse d'écraser (comme attendu pour le non-écrasement)"
        raise Warn("os.rename ÉCRASE la destination : le code doit tester l'existence avant")

    @check("noms accentués et unicode")
    def _():
        names = ["été 1987 - Noël.jpg", "日本語 ファイル.jpg", "ça va ? non.jpg".replace("?", ""), "Émile & Zoé #1.jpg"]
        for n in names:
            (fs / n).write_bytes(b"1")
        found = {p.name for p in fs.iterdir()}
        missing = [n for n in names if n not in found]
        if missing:
            raise RuntimeError(f"noms perdus : {missing}")
        return f"{len(names)} noms relus à l'identique"

    @check("chemin de plus de 260 car.")
    def _():
        d = fs
        while len(str(d)) < 300:
            d = d / ("d" * 40)
        try:
            d.mkdir(parents=True)
            (d / "f.jpg").write_bytes(b"1")
        except OSError as e:
            raise Warn(
                f"chemins longs refusés ({e}) : activer LongPathsEnabled ou garder les dossiers courts"
            ) from None
        return f"chemin de {len(str(d))} caractères accepté"

    @check("supprimer un fichier ouvert")
    def _():
        p = fs / "open.txt"
        p.write_text("x")
        with p.open("rb"):
            try:
                p.unlink()
            except PermissionError:
                raise Warn(
                    "suppression refusée tant qu'un lecteur garde le fichier ouvert (Windows) : fermer avant"
                ) from None
        return "suppression autorisée pendant la lecture (Linux)"

    @check("SQLite WAL")
    def _():
        db = work / "t.db"
        c1 = sqlite3.connect(db)
        c1.execute("pragma journal_mode=wal")
        c1.execute("create table t(x)")
        c1.commit()
        c1.execute("insert into t values (1)")  # écriture en cours
        c2 = sqlite3.connect(db)
        n = c2.execute("select count(*) from t").fetchone()[0]
        c1.commit()
        c1.close()
        c2.close()
        return f"lecture pendant écriture : {n} ligne(s) visibles avant validation"

    @check("instances + verrou de migration")
    def _():
        # Deux processus créent une instance en même temps : la migration de la base commune prend le verrou de fichier.
        cmds = [[sys.executable, "-m", "app.console", "create-instance", i, "--owner", i] for i in ("poc", "poc2")]
        ps = [
            subprocess.Popen(
                c,
                env=env,
                cwd=SERVER,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            for c in cmds
        ]
        outs = [p.communicate(timeout=180) for p in ps]
        bad = [(p.returncode, o[1][-300:]) for p, o in zip(ps, outs, strict=True) if p.returncode]
        if bad:
            raise RuntimeError(f"échec : {bad}")
        return "2 instances créées en parallèle"

    @check("scan + miniatures")
    def _():
        ex = find_exiftool()
        if not ex:
            raise Skip("exiftool absent : scan non testé")
        from PIL import Image

        lib = data / "instances" / "poc" / "library" / "2020" / "2020-01-01 - Test"
        lib.mkdir(parents=True, exist_ok=True)
        import random

        rnd = random.Random(1)
        for i in range(24):
            im = (
                Image.effect_noise((3000, 2000), 60).convert("RGB")
                if i % 2
                else Image.new("RGB", (3000, 2000), (rnd.randrange(255), 90, 120))
            )
            im.save(lib / f"Test - {i:03d}.jpg", quality=90)
        t = time.time()
        r = run([sys.executable, "-m", "app.library", "scan", "--instance", "poc"], env=env, cwd=SERVER)
        if r.returncode:
            raise RuntimeError((r.stderr or r.stdout)[-400:])
        thumbs = list((data / "instances" / "poc" / "state" / "thumbs").rglob("*.webp"))
        if len(thumbs) < 24:
            raise RuntimeError(f"{len(thumbs)} miniatures pour 24 photos")
        return f"24 JPEG de 6 Mpx indexés, {len(thumbs)} miniatures, {time.time() - t:.1f} s"

    @check("serveur + interface")
    def _():
        import socket

        port = free_port(18900)
        senv = dict(env, GALADRIEL_COOKIE_SECURE="false")
        if static_dir():
            senv["GALADRIEL_STATIC"] = str(static_dir())
        logfile = work / "server.log"  # fichier et non tube : rien ne bloque si le serveur écrit beaucoup
        cmd = [sys.executable, "-m", "uvicorn", "app.main:create_app", "--factory", "--host", "127.0.0.1"]
        with logfile.open("wb") as lf:
            p = subprocess.Popen(
                cmd + ["--port", str(port), "--log-level", "info"],
                env=senv,
                cwd=SERVER,
                stdout=lf,
                stderr=subprocess.STDOUT,
                creationflags=POPEN_GROUP,
            )
        t = time.time()

        def tail() -> str:
            lines = logfile.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-12:]
            with socket.socket() as s_:
                s_.settimeout(2)
                listening = s_.connect_ex(("127.0.0.1", port)) == 0
            state = "vivant" if p.poll() is None else f"arrêté (code {p.returncode})"
            return f"processus {state}, port {port} {'ouvert' if listening else 'FERMÉ'} ; journal : " + " | ".join(
                lines
            )

        try:
            health = None
            while time.time() - t < 120:
                if p.poll() is not None:
                    raise RuntimeError("le serveur s'est arrêté : " + tail())
                try:
                    health = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5))
                    break
                except OSError:
                    time.sleep(1)
            if not health:
                raise RuntimeError("pas de réponse sur /api/health en 120 s : " + tail())
            page = "interface non servie (frontend/dist absent)"
            if static_dir():
                body = (
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read(400).decode("utf-8", "replace")
                )
                page = (
                    "interface servie" if "<div id=" in body or "<html" in body.lower() else "page d'accueil inattendue"
                )
            return f"/api/health {health} ; {page} ; démarrage {time.time() - t:.1f} s"
        finally:
            stop(p)
            keep = Path("selftest-server.log")
            keep.write_bytes(logfile.read_bytes())  # le journal du serveur reste à côté du rapport

    @check("Syncthing")
    def _():
        st = find_syncthing()
        if not st:
            raise Skip("syncthing absent (python poc/fetch_tools.py)")
        v = run([st, "--version"]).stdout.strip()
        home, port, key = work / "st", free_port(18400), uuid.uuid4().hex
        home.mkdir(exist_ok=True)
        senv = dict(env, STGUIAPIKEY=key, STNOUPGRADE="1")
        p = subprocess.Popen(
            [st, "serve", "--home", str(home), "--no-browser", "--gui-address", f"127.0.0.1:{port}"],
            env=senv,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=POPEN_GROUP,
        )
        try:
            t = time.time()
            while time.time() - t < 60:
                if p.poll() is not None:
                    raise RuntimeError(
                        "Syncthing s'est arrêté : " + (p.stdout.read() or b"").decode("utf-8", "replace")[-300:]
                    )
                try:
                    rq = urllib.request.Request(
                        f"http://127.0.0.1:{port}/rest/system/status", headers={"X-API-Key": key}
                    )
                    my = json.load(urllib.request.urlopen(rq, timeout=2))["myID"]
                    return f"{v} ; identifiant d'appareil {my[:7]}… ; prêt en {time.time() - t:.1f} s"
                except OSError:
                    time.sleep(0.5)
            raise RuntimeError("l'API de Syncthing ne répond pas en 60 s")
        finally:
            stop(p)

    bad = [r for r in REPORT if r["status"] == "ECHEC"]
    warn = [r for r in REPORT if r["status"] == "ATTENTION"]
    out = Path("selftest-report.json").resolve()
    out.write_text(
        json.dumps(
            {
                "platform": platform.platform(),
                "python": platform.python_version(),
                "when": time.strftime("%Y-%m-%d %H:%M:%S"),
                "results": REPORT,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\n{len(REPORT)} vérifications : {len(bad)} échec(s), {len(warn)} attention(s). Rapport : {out}")
    if not a.keep and not a.workdir:
        import shutil

        shutil.rmtree(work, ignore_errors=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
