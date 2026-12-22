"""Identifiant d'appareil Syncthing : vérification et forme canonique, sans appeler Syncthing (l'instance n'en a pas
la clé). Portage de `lib/protocol/deviceid.go` et `luhn.go` de Syncthing : 52 caractères base32 (SHA-256 du
certificat), plus un caractère de contrôle Luhn (base 32) par groupe de 13, affichés en 8 groupes de 7.

La forme ancienne sans caractères de contrôle (52 caractères) est refusée : une faute de frappe y passerait inaperçue.
"""

from __future__ import annotations

import base64

_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


def _luhn32(s: str) -> str:
    factor, total = 1, 0
    for ch in s:
        cp = _ALPHABET.find(ch)
        if cp < 0:
            raise ValueError("caractère invalide")
        addend = factor * cp
        factor = 1 if factor == 2 else 2
        total += addend // 32 + addend % 32
    return _ALPHABET[(32 - total % 32) % 32]


def canonical(value: str) -> str:
    """`XXXXXXX-XXXXXXX-…` (8 groupes de 7) ; `ValueError` avec un message lisible sinon."""
    s = (value or "").strip().strip("=").upper()
    s = s.replace("0", "O").replace("1", "I").replace("8", "B")
    s = s.replace("-", "").replace(" ", "")
    if len(s) != 56:
        raise ValueError("un identifiant d'appareil a 56 caractères (8 groupes de 7)")
    raw = ""
    for i in range(4):
        group, check = s[i * 14 : i * 14 + 13], s[i * 14 + 13]
        if _luhn32(group) != check:
            raise ValueError("identifiant d'appareil mal recopié (caractère de contrôle faux)")
        raw += group
    try:
        decoded = base64.b32decode(raw + "====")
    except ValueError:
        raise ValueError("identifiant d'appareil invalide") from None
    if len(decoded) != 32 or decoded == bytes(32):
        raise ValueError("identifiant d'appareil invalide")
    return "-".join(s[i : i + 7] for i in range(0, 56, 7))


def from_bytes(raw: bytes) -> str:
    """Forme canonique d'un identifiant de 32 octets (tests, outils)."""
    if len(raw) != 32:
        raise ValueError("32 octets attendus")
    s = base64.b32encode(raw).decode().rstrip("=")
    s = "".join(s[i : i + 13] + _luhn32(s[i : i + 13]) for i in range(0, 52, 13))
    return "-".join(s[i : i + 7] for i in range(0, 56, 7))
