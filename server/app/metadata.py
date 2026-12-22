"""Dates EXIF / XMP à partir d'une date partielle, et présence d'exiftool."""

from __future__ import annotations

import re
import shutil

_DATE_RE = re.compile(r"^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?$")


def exif_datetime(value: str) -> str:
    """Convertit une date partielle en `AAAA:MM:JJ HH:MM:SS` (mois/jour = 01, heure = midi si inconnus)."""
    m = _DATE_RE.match(value.strip())
    if not m:
        raise ValueError("date invalide")
    y, mo, d, hh, mm, ss = m.groups()
    return f"{y}:{mo or '01'}:{d or '01'} {hh or '12'}:{mm or '00'}:{ss or '00'}"


def xmp_date(value: str) -> str:
    """Date XMP à la précision saisie (`1985`, `1985:07`, `1985:07:14`, `1985:07:14 08:30:00`).

    L'EXIF n'accepte qu'une date complète : c'est le XMP qui garde la précision, relue par le scanner.
    """
    m = _DATE_RE.match(value.strip())
    if not m:
        raise ValueError("date invalide")
    y, mo, d, hh, mm, ss = m.groups()
    out = ":".join(p for p in (y, mo, d) if p)
    if hh:
        out += f" {hh}:{mm}:{ss or '00'}"
    return out


def exiftool_available() -> bool:
    return shutil.which("exiftool") is not None
