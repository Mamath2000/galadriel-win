"""Normalisation des noms de lieux pour la recherche : minuscules, sans accents, mots séparés par une espace."""

from __future__ import annotations

import re
import unicodedata

_SEP = re.compile(r"[^0-9a-z]+")


def normalize(name: str) -> str:
    """`Neuville-de-Poitou` → `neuville de poitou`, `Saint-Étienne` → `saint etienne`, `L'Isle` → `l isle`."""
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold()
    s = s.replace("œ", "oe").replace("æ", "ae").replace("ß", "ss")
    return _SEP.sub(" ", s).strip()


def matches(key: str, name: str) -> bool:
    """Chaque mot de `key` (déjà normalisée) commence un mot du nom, dans n'importe quel ordre ; clé vide : tout nom."""
    text = f" {normalize(name)}"
    return all(f" {word}" in text for word in key.split())


def prefix_bounds(prefix: str) -> tuple[str, str]:
    """Bornes d'une recherche par préfixe sur une clé normalisée (ASCII) : `clé >= début AND clé < fin`, ce qui utilise
    l'index de la clé, en SQLite comme en PostgreSQL (`neuv` → `neuv` .. `neuw`)."""
    return prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1)
