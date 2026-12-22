"""Recherche : texte normalisé (minuscules, sans accents) et lecture des dates dans une requête.

La normalisation est faite en Python, au scan, dans `photo.search_text` : un `LIKE` suffit ensuite, sur SQLite comme
sur PostgreSQL, sans `unaccent` ni fonction SQL propre à un moteur.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

MONTHS = {
    "janvier": 1,
    "fevrier": 2,
    "mars": 3,
    "avril": 4,
    "mai": 5,
    "juin": 6,
    "juillet": 7,
    "aout": 8,
    "septembre": 9,
    "octobre": 10,
    "novembre": 11,
    "decembre": 12,
}
_SEP = re.compile(r"[\s/_\-.,;:|()\[\]'\"«»!?]+")
_YEAR = re.compile(r"^(18|19|20)\d{2}$")
_DECADE = re.compile(r"^((?:18|19|20)\d)0s$|^(\d)0s$")  # 1970s, 70s
_STOP = {"de", "du", "des", "la", "le", "les", "en", "et", "a", "au", "aux", "l", "d"}


def normalize(text: str | None) -> str:
    """« Noël à Saint-Malo » → « noel a saint malo »."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c)).lower()
    return " ".join(t for t in _SEP.split(plain) if t)


def search_text(*parts: str | None) -> str:
    """Texte indexé d'une photo, mots séparés par des espaces et bornés (`' noel '`) pour les recherches par mot."""
    words = " ".join(normalize(p) for p in parts if p)
    return f" {words} " if words else ""


@dataclass
class Query:
    year: int | None = None
    month: int | None = None
    decade: int | None = None
    words: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"year": self.year, "month": self.month, "decade": self.decade, "words": self.words}


def parse(q: str) -> Query:
    """Lit années (`1977`), décennies (`1970s`, `années 70`), mois (`juillet`) ; le reste est cherché dans le texte."""
    out = Query()
    tokens = normalize(q).split()
    i = 0
    while i < len(tokens):
        t = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if t in ("annee", "annees") and re.fullmatch(r"\d0|(18|19|20)\d0", nxt):
            out.decade = int(nxt) if len(nxt) == 4 else 1900 + int(nxt)
            i += 2
            continue
        if _YEAR.match(t) and out.year is None:
            out.year = int(t)
        elif (m := _DECADE.match(t)) and out.decade is None:
            out.decade = int(m.group(1)) * 10 if m.group(1) else 1900 + int(m.group(2)) * 10
        elif t in MONTHS and out.month is None:
            out.month = MONTHS[t]
        elif t not in _STOP:
            out.words.append(t)
        i += 1
    return out
