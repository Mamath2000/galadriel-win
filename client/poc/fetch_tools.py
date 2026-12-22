"""Télécharge exiftool et Syncthing pour Windows dans `tools/` (POC GalWin, homelab#505).

    python client/poc/fetch_tools.py [--no-exiftool] [--no-syncthing]

- Syncthing : dernière version publiée sur GitHub (syncthing/syncthing), zip Windows amd64, empreinte SHA-256 vérifiée
  d'après le fichier `sha256sum.txt.asc` de la même publication (la signature GPG n'est PAS vérifiée).
- exiftool : exiftool.org (version lue dans `ver.txt`), sinon SourceForge ; aucune empreinte publiée à vérifier ici.
Ces fichiers viennent d'Internet : ne les lancer que si vous faites confiance à ces sites.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import shutil
import sys
import urllib.request
import zipfile

from common import IS_WIN, TOOLS

UA = {"User-Agent": "galwin-poc/0.1"}
FALLBACK_EXIFTOOL = "13.70"


def get(url: str, timeout: int = 120) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def fetch_syncthing() -> None:
    rel = json.loads(get("https://api.github.com/repos/syncthing/syncthing/releases/latest"))
    assets = {a["name"]: a["browser_download_url"] for a in rel["assets"]}
    zname = next((n for n in assets if re.fullmatch(r"syncthing-windows-amd64-v[\d.]+\.zip", n)), None)
    if not zname:
        raise SystemExit("zip Windows amd64 introuvable dans la dernière publication de Syncthing")
    data = get(assets[zname])
    sums = next((u for n, u in assets.items() if n.startswith("sha256sum")), None)
    if sums:
        text = get(sums).decode("utf-8", "replace")
        m = re.search(rf"^([0-9a-f]{{64}})\s+\*?{re.escape(zname)}\s*$", text, re.M)
        if not m:
            raise SystemExit(f"{zname} absent de {sums.rsplit('/', 1)[-1]}")
        if hashlib.sha256(data).hexdigest() != m.group(1):
            raise SystemExit("empreinte SHA-256 de Syncthing incorrecte : téléchargement rejeté")
        print(f"Syncthing {rel['tag_name']} : SHA-256 vérifiée")
    else:
        print("Syncthing : pas de fichier d'empreintes dans la publication, rien de vérifié")
    dest = TOOLS / "syncthing"
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for n in z.namelist():
            if n.endswith("syncthing.exe"):
                (dest / "syncthing.exe").write_bytes(z.read(n))
    if not (dest / "syncthing.exe").is_file():
        raise SystemExit("syncthing.exe absent du zip")
    print(f"-> {dest / 'syncthing.exe'}")


def fetch_exiftool() -> None:
    try:
        ver = get("https://exiftool.org/ver.txt", 30).decode().strip()
        if not re.fullmatch(r"[\d.]+", ver):
            raise ValueError(ver)
    except Exception:  # noqa: BLE001
        ver = FALLBACK_EXIFTOOL
    name = f"exiftool-{ver}_64.zip"
    data = None
    for url in (f"https://exiftool.org/{name}", f"https://sourceforge.net/projects/exiftool/files/{name}/download"):
        try:
            data = get(url)
            if data[:2] == b"PK":
                break
            data = None
        except Exception as e:  # noqa: BLE001
            print(f"  {url} : {e}")
    if not data:
        raise SystemExit(f"{name} introuvable (exiftool.org, SourceForge)")
    dest = TOOLS / "exiftool"
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for n in z.namelist():
            rel = n.split("/", 1)[-1] if "/" in n else n
            if not rel or n.endswith("/"):
                continue
            target = dest / ("exiftool.exe" if rel.startswith("exiftool(-k)") else rel)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(n))
    if not (dest / "exiftool.exe").is_file():
        raise SystemExit("exiftool.exe absent du zip")
    print(f"exiftool {ver} -> {dest / 'exiftool.exe'}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-exiftool", action="store_true")
    ap.add_argument("--no-syncthing", action="store_true")
    a = ap.parse_args()
    if not IS_WIN:
        sys.exit("Ce téléchargement vise Windows. Sous Linux : paquets du système (exiftool, syncthing).")
    if not a.no_exiftool:
        fetch_exiftool()
    if not a.no_syncthing:
        fetch_syncthing()
