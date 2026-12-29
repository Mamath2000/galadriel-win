"""Lecture des métadonnées par lots avec un seul processus exiftool (`-stay_open`)."""

from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path

# Balises lues (groupe famille 0 : `EXIF:…`, `XMP:…`, `IPTC:…`, `Composite:…`).
TAGS = [
    "-EXIF:DateTimeOriginal",
    "-EXIF:CreateDate",
    "-XMP-photoshop:DateCreated",
    "-XMP:Subject",
    "-XMP:HierarchicalSubject",
    "-IPTC:Keywords",
    "-XMP:Description",
    "-EXIF:ImageDescription",
    "-IPTC:Caption-Abstract",
    "-XMP:Location",
    "-XMP:City",
    "-XMP:Country",
    "-XMP-xmpMM:DerivedFromFilePath",  # original d'une photo exportée (homelab#521)
    "-XMP-xmpMM:DerivedFromDocumentID",
    "-Composite:GPSLatitude",
    "-Composite:GPSLongitude",
    "-Composite:ImageSize",
    "-EXIF:Orientation",
    "-EXIF:Make",  # appareil : affiché pour les photos du téléphone (homelab#477)
    "-EXIF:Model",
    # Vidéos : date locale de l'iPhone, sinon date UTC (rendue en heure locale, `QuickTimeUTC`), ou celle du caméscope.
    "-QuickTime:CreationDate",
    "-QuickTime:CreateDate",
    "-QuickTime:Make",
    "-QuickTime:Model",
    "-RIFF:DateTimeOriginal",
    "-H264:DateTimeOriginal",
    "-Composite:Rotation",
    "-XMP:GPSLatitude",  # position d'une vidéo, écrite dans son XMP annexe
    "-XMP:GPSLongitude",
]
_VIDEO = ["-api", "largefilesupport=1", "-api", "QuickTimeUTC=1"]
_READY = b"{ready}"


def run_once(args: list[str], *, timeout: float | None = None) -> bytes:
    """One-shot exiftool call, returns its standard output.

    The arguments go through stdin (`-@ -`) as UTF-8 and not on the command line: on Windows exiftool decodes the
    command line with the ANSI code page, which mangles a file name outside it (Japanese, emoji...)."""
    return subprocess.run(
        ["exiftool", "-charset", "filename=utf8", "-@", "-"],
        input="\n".join(args).encode("utf-8"),
        capture_output=True,
        check=True,
        timeout=timeout,
    ).stdout


class ExifToolError(RuntimeError):
    pass


class ExifTool:
    """`with ExifTool() as et: et.read([chemins])` → une liste de dictionnaires, dans l'ordre des chemins."""

    def __init__(self, executable: str = "exiftool"):
        self._exe = executable
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()

    def __enter__(self) -> ExifTool:
        self._proc = subprocess.Popen(
            [self._exe, "-stay_open", "True", "-@", "-"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        return self

    def __exit__(self, *_exc) -> None:
        if self._proc is None:
            return
        try:
            assert self._proc.stdin
            self._proc.stdin.write(b"-stay_open\nFalse\n")
            self._proc.stdin.flush()
            self._proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            self._proc.kill()
        self._proc = None

    def run(self, args: list[str]) -> str:
        """Exécute une commande exiftool (une option ou un fichier par élément) et rend sa sortie standard."""
        assert self._proc and self._proc.stdin and self._proc.stdout, "ExifTool doit être utilisé dans un `with`"
        if any("\n" in a for a in args):
            raise ValueError("argument exiftool sur plusieurs lignes")
        with self._lock:
            # File names are UTF-8 on the wire; exiftool assumes the system code page on Windows without this.
            args = ["-charset", "filename=utf8", *args]
            self._proc.stdin.write(("\n".join(args) + "\n-execute\n").encode())
            self._proc.stdin.flush()
            out = bytearray()
            while not out.rstrip().endswith(_READY):
                chunk = self._proc.stdout.read1(65536)
                if not chunk:
                    raise ExifToolError("exiftool s'est arrêté")
                out += chunk
        return bytes(out).rstrip()[: -len(_READY)].strip().decode(errors="replace")

    def read_all(self, path: Path) -> dict:
        """Toutes les balises d'un fichier, `Groupe:Nom` (famille 1) → `desc` (libellé français), `val`, et `num` si la
        valeur brute diffère ; dictionnaire vide si le fichier est illisible."""
        args = ["-json", "-l", "-a", "-G1", "-lang", "fr", "-charset", "filename=utf8", *_VIDEO]
        body = self.run([*args, str(path)])
        rows = json.loads(body) if body else []
        return rows[0] if rows else {}

    def read(self, paths: list[Path]) -> list[dict]:
        if not paths:
            return []
        args = ["-json", "-G", "-n", "-charset", "filename=utf8", *_VIDEO, *TAGS]
        body = self.run(args + [str(p) for p in paths])
        rows = json.loads(body) if body else []
        # exiftool may echo `C:/dir/f.jpg` for `C:\dir\f.jpg` on Windows: compare normalized paths.
        by_path = {os.path.normcase(os.path.normpath(r.get("SourceFile", ""))): r for r in rows}
        # Fichier illisible : exiftool l'omet de la sortie ; on rend un dictionnaire vide à sa place.
        return [by_path.get(os.path.normcase(os.path.normpath(str(p))), {}) for p in paths]
