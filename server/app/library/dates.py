"""Date de prise de vue d'un fichier de la bibliothèque : valeur, précision et source.

Ordre de décision :

1. date XMP partielle (`XMP-photoshop:DateCreated` : `1970`, `1970:07`…), écrite exprès par l'export : retenue ;
2. date EXIF, si elle concorde avec l'année du chemin à un an près (ou si le chemin n'a pas d'année) ;
3. année (ou mois) déduite du nom de dossier : `1977/`, `1977 - Noël/`, `1977-07 - Vacances/` ;
4. date déduite du nom de fichier (`20050714_153012.jpg`, `IMG_20050714…`, `2005-07-14 …`), faute de mieux ;
5. inconnue.

Le cas 2 écarte la date d'un scan au téléphone (EXIF = jour du scan, rangé dans `1967/`) tout en gardant celle d'une
vraie photo numérique. L'ancien export écrit une date partielle en `AAAA:01:01 12:00:00` (année seule) ou
`AAAA:MM:01 12:00:00` (mois seul) : ces motifs sont relus avec leur précision.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath

from ..db.models import DatePrecision, DateSource

_FILE_DATE = re.compile(r"^(\d{4}):(\d{2}):(\d{2})[ T](\d{2}):(\d{2}):(\d{2})")
_XMP_DATE = re.compile(r"^(\d{4})(?:[:-](\d{2}))?(?:[:-](\d{2}))?(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?")
# Segment de dossier : « 1977 », « 1977 - Noël », « 1977-07 - Vacances », « 1977_07 ».
_DIR_DATE = re.compile(r"^((?:18|19|20)\d{2})(?:[-_.](0[1-9]|1[0-2]))?(?:$|[\s_-])")
# Nom de fichier : 20050714_153012, IMG_20050714_153012, 2005-07-14 15.30.12, 2005-07-14.
_NAME_DATE = re.compile(
    r"(?<!\d)((?:18|19|20)\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])"
    r"(?:[ _T-]?([01]\d|2[0-3])[-_.:h]?([0-5]\d)[-_.:m]?([0-5]\d))?(?!\d)"
)
_VIDEO_DATES = ("QuickTime:CreationDate", "QuickTime:CreateDate", "RIFF:DateTimeOriginal", "H264:DateTimeOriginal")
_YEAR_TOLERANCE = 1  # « Noël 2005 » peut contenir des photos du 1er janvier 2006


@dataclass(frozen=True)
class ResolvedDate:
    when: datetime | None
    precision: DatePrecision | None
    source: DateSource

    @classmethod
    def unknown(cls) -> ResolvedDate:
        return cls(None, None, DateSource.UNKNOWN)


def _valid(y: int, mo: int = 1, d: int = 1, hh: int = 0, mm: int = 0, ss: int = 0) -> datetime | None:
    try:
        return datetime(y, mo, d, hh, mm, ss)
    except ValueError:
        return None


def parse_exif(value: object) -> tuple[datetime, DatePrecision] | None:
    """`AAAA:MM:JJ HH:MM:SS` ; les motifs de date partielle (midi pile le 1er) gardent leur précision."""
    m = _FILE_DATE.match(str(value or ""))
    if not m:
        return None
    y, mo, d, hh, mm, ss = map(int, m.groups())
    when = _valid(y, mo, d, hh, mm, ss)
    if when is None or y < 1800:  # « 0000:00:00 00:00:00 » des appareils non réglés
        return None
    if (d, hh, mm, ss) == (1, 12, 0, 0):
        return (datetime(y, 1, 1), DatePrecision.YEAR) if mo == 1 else (datetime(y, mo, 1), DatePrecision.MONTH)
    return when, DatePrecision.TIME


def shot_at(meta: dict) -> tuple[datetime, DatePrecision] | None:
    """Date de prise de vue écrite par l'appareil : EXIF d'une photo, sinon celle d'une vidéo (jamais avant 1990 : une
    horloge non réglée y laisse 1904 ou 1970)."""
    for tag in ("EXIF:DateTimeOriginal", "EXIF:CreateDate"):
        if got := parse_exif(meta.get(tag)):
            return got
    for tag in _VIDEO_DATES:
        if (got := parse_exif(meta.get(tag))) and got[0].year >= 1990:
            return got
    return None


def parse_xmp(value: object) -> tuple[datetime, DatePrecision] | None:
    """Date XMP, éventuellement partielle : `1970`, `1970:07`, `1970:07:14`, `1970:07:14 15:30[:12]`."""
    m = _XMP_DATE.match(str(value or "").strip())
    if not m:
        return None
    y, mo, d, hh, mm, ss = m.groups()
    precision = (
        DatePrecision.TIME if hh else DatePrecision.DAY if d else DatePrecision.MONTH if mo else DatePrecision.YEAR
    )
    when = _valid(int(y), int(mo or 1), int(d or 1), int(hh or 0), int(mm or 0), int(ss or 0))
    return (when, precision) if when else None


def from_dirs(rel: PurePosixPath) -> tuple[datetime, DatePrecision] | None:
    """Date du dossier le plus profond qui en porte une."""
    for part in reversed(rel.parent.parts):
        m = _DIR_DATE.match(part)
        if m:
            y, mo = m.groups()
            when = _valid(int(y), int(mo or 1))
            if when:
                return when, DatePrecision.MONTH if mo else DatePrecision.YEAR
    return None


def from_name(rel: PurePosixPath) -> tuple[datetime, DatePrecision] | None:
    m = _NAME_DATE.search(rel.stem)
    if not m:
        return None
    y, mo, d, hh, mm, ss = m.groups()
    if hh:
        when = _valid(int(y), int(mo), int(d), int(hh), int(mm), int(ss))
        if when:
            return when, DatePrecision.TIME
    when = _valid(int(y), int(mo), int(d))
    return (when, DatePrecision.DAY) if when else None


def resolve(meta: dict, rel: PurePosixPath) -> tuple[ResolvedDate, bool]:
    """Date d'un fichier et indicateur « EXIF de prise de vue fiable » (faux pour un scan : GPS ignoré aussi)."""
    exif = shot_at(meta)
    dirs = from_dirs(rel)
    exif_trusted = exif is not None and (dirs is None or abs(exif[0].year - dirs[0].year) <= _YEAR_TOLERANCE)

    xmp = parse_xmp(meta.get("XMP:DateCreated"))
    if xmp:
        return ResolvedDate(*xmp, DateSource.EXIF), exif is None or exif_trusted
    if exif and exif_trusted:
        return ResolvedDate(*exif, DateSource.EXIF), True
    if dirs:
        return ResolvedDate(*dirs, DateSource.PATH), False
    name = from_name(rel)
    if name:
        return ResolvedDate(*name, DateSource.PATH), False
    return ResolvedDate.unknown(), False
