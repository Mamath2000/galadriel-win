"""Toutes les données EXIF d'une photo de l'atelier, en lecture seule (homelab#489).

Les champs utiles sont mis en forme dans quatre sections ; le reste suit, par groupe exiftool, avec ses libellés
français (traduction partielle). Ce qui décrit le serveur (dossier, droits, dates d'accès) n'est jamais rendu.
"""

from __future__ import annotations

import re
from pathlib import Path

from ..library.exiftool import ExifTool

MAX_VALUE = 2000  # caractères gardés d'une valeur (historiques XMP de plusieurs Mo)
_SYSTEM = {"System:FileSize", "System:FileModifyDate"}  # seuls champs du système de fichiers rendus
_BINARY = re.compile(r"^\(Binary data (\d+) bytes.*\)$")
# Groupes où chercher un champ, par priorité : IFD1 est la vignette, et les notes du fabricant répètent des champs.
_GROUPS = ("ExifIFD", "IFD0", "Composite")


class UnreadableExif(RuntimeError):
    pass


class _Fields:
    """Champs d'un fichier (`Groupe:Nom` → `desc`, `val`, et `num` s'il diffère), et ceux déjà placés."""

    def __init__(self, meta: dict):
        self.meta = {
            k: v
            for k, v in meta.items()
            if isinstance(v, dict) and (not k.startswith("System:") or k in _SYSTEM) and k != "ExifTool:ExifToolVersion"
        }
        self.used: set[str] = set()

    def _find(self, name: str) -> str | None:
        keys = [name] if ":" in name else [f"{g}:{name}" for g in _GROUPS]
        return next((k for k in keys if _text(self.meta.get(k, {}).get("val"))), None)

    def text(self, name: str) -> str | None:
        key = self._find(name)
        if key is None:
            return None
        self.used.add(key)
        return _text(self.meta[key]["val"])

    def number(self, name: str) -> float | None:
        """Valeur brute, sans l'unité ni la mise en forme d'exiftool."""
        key = self._find(name)
        if key is None:
            return None
        try:
            value = float(self.meta[key].get("num", self.meta[key]["val"]))
        except (TypeError, ValueError):
            return None
        self.used.add(key)
        return value


def _text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return ", ".join(t for t in map(_text, value) if t)
    text = str(value).strip()
    if m := _BINARY.match(text):
        return f"Données binaires ({int(m[1]):,} octets)".replace(",", " ")
    return text if len(text) <= MAX_VALUE else text[:MAX_VALUE] + "…"


def _fr(value: float, digits: int) -> str:
    """Nombre à la française, sans zéros inutiles : 1,8 ; 115."""
    text = f"{value:.{digits}f}"
    return (text.rstrip("0").rstrip(".") if "." in text else text).replace(".", ",")


def _date(f: _Fields) -> str | None:
    for name, offset in (("DateTimeOriginal", "OffsetTimeOriginal"), ("CreateDate", "OffsetTimeDigitized")):
        if when := f.text(name):
            return " ".join(x for x in (when, f.text(offset)) if x)
    for name in ("Keys:CreationDate", "QuickTime:CreateDate"):  # vidéo
        if when := f.text(name):
            return when
    return None


def _exposure(f: _Fields) -> str | None:
    text = f.text("ExposureTime")
    return f"{text.replace('.', ',')} s" if text else None


def _aperture(f: _Fields) -> str | None:
    n = f.number("FNumber")
    return f"f/{_fr(n, 1)}" if n else None


def _iso(f: _Fields) -> str | None:
    text = f.text("ISO")
    return f"ISO {text}" if text else None


def _focal(f: _Fields) -> str | None:
    n, equiv = f.number("FocalLength"), f.number("FocalLengthIn35mmFormat")
    if not n:
        return f"{_fr(equiv, 0)} mm (équivalent 35 mm)" if equiv else None
    return f"{_fr(n, 2)} mm" + (f" ({_fr(equiv, 0)} mm équiv.)" if equiv else "")


def _degrees(f: _Fields, name: str, positive: str, negative: str) -> str | None:
    n = f.number(f"Composite:{name}")
    return None if n is None else f"{_fr(abs(n), 5)} {positive if n >= 0 else negative}"


def _altitude(f: _Fields) -> str | None:
    n = f.number("Composite:GPSAltitude")
    return None if n is None else f"{_fr(n, 0)} m"


def _size(f: _Fields) -> str | None:
    text = f.text("Composite:ImageSize")
    return f"{text.replace('x', ' × ')} px" if text else None


def _weight(f: _Fields) -> str | None:
    n = f.number("System:FileSize")
    if n is None:
        return None
    return f"{_fr(n / 1e6, 1)} Mo" if n >= 1e6 else f"{_fr(n / 1e3, 0)} ko"


def _rows(*rows: tuple[str, str | None]) -> list[dict]:
    return [{"name": name, "value": value} for name, value in rows if value]


def describe(meta: dict) -> dict:
    """`sections` : les champs utiles (une section sans donnée est vide) ; `others` : tous les autres, par groupe."""
    f = _Fields(meta)
    sections = [
        {
            "title": "Prise de vue",
            "rows": _rows(
                ("Date et heure", _date(f)),
                ("Temps de pose", _exposure(f)),
                ("Ouverture", _aperture(f)),
                ("Sensibilité", _iso(f)),
                ("Focale", _focal(f)),
                ("Flash", f.text("Flash")),
            ),
        },
        {
            "title": "Appareil",
            "rows": _rows(
                ("Marque", f.text("Make") or f.text("Keys:Make")),
                ("Modèle", f.text("Model") or f.text("Keys:Model")),
                ("Objectif", f.text("LensModel")),
                ("Logiciel", f.text("Software")),
            ),
        },
        {
            "title": "Position",
            "rows": _rows(
                ("Latitude", _degrees(f, "GPSLatitude", "N", "S")),
                ("Longitude", _degrees(f, "GPSLongitude", "E", "O")),
                ("Altitude", _altitude(f)),
            ),
        },
        {
            "title": "Fichier",
            "rows": _rows(
                ("Format", f.text("File:FileType")),
                ("Dimensions", _size(f)),
                ("Durée", f.text("QuickTime:Duration")),
                ("Codec", f.text("Track1:CompressorID")),
                ("Orientation", f.text("Orientation")),
                ("Espace de couleurs", f.text("ColorSpace")),
                ("Poids", _weight(f)),
                ("Modifié le", f.text("System:FileModifyDate")),
            ),
        },
    ]
    others: dict[str, list[dict]] = {}
    for key, field in f.meta.items():
        value = _text(field.get("val"))
        if key in f.used or not value:
            continue
        group, _, name = key.partition(":")
        others.setdefault(group, []).append({"name": field.get("desc") or name, "value": value})
    return {"sections": sections, "others": [{"title": g, "rows": rows} for g, rows in others.items()]}


def read(path: Path, exiftool: str = "exiftool") -> dict:
    """Données de `path` ; `UnreadableExif` si exiftool n'en tire rien."""
    try:
        with ExifTool(exiftool) as et:
            meta = et.read_all(path)
    except (OSError, RuntimeError, ValueError) as e:
        raise UnreadableExif(str(e) or type(e).__name__) from None
    # exiftool reconnaît aussi du texte ou une archive : seule une image ou une vidéo a des données à montrer.
    mime = (meta.get("File:MIMEType") or {}).get("val")
    if "ExifTool:Error" in meta or not str(mime).startswith(("image/", "video/")):
        raise UnreadableExif("fichier absent ou format non reconnu")
    return {"file": path.name, **describe(meta)}
