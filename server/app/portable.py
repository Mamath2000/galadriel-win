"""Noms de fichiers et de dossiers que Windows accepte (homelab#507).

L'atelier est partagé par Syncthing avec le PC GalWin : Syncthing sous Windows refuse de créer un nom interdit
(`:`, `?`, `*`, `"`, `<`, `>`, `|`, caractère de contrôle, espace ou point final, nom réservé comme `CON` ou `COM1`,
avec ou sans extension) et le fichier ne serait jamais reçu. Ce qui entre dans l'atelier est donc renommé ici ; les
collisions de casse (`a.jpg` et `A.jpg`, un seul fichier sous Windows) sont traitées par l'appelant.
"""

from __future__ import annotations

import re

_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# Windows : noms de périphériques, quelle que soit l'extension (`CON.jpg`, `com1.tar.gz`), espaces finaux compris.
_RESERVED = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])", re.IGNORECASE)


def portable(name: str) -> str:
    """`name` tel que Windows l'accepte ; inchangé s'il l'est déjà. Toujours non vide."""
    clean = _FORBIDDEN.sub("_", name)
    stripped = clean.rstrip(" .")
    if stripped != clean:
        clean = stripped + "_"
    if _RESERVED.fullmatch(clean.split(".", 1)[0].rstrip(" ")):
        clean = "_" + clean
    return clean or "_"


def is_portable(name: str) -> bool:
    return portable(name) == name
