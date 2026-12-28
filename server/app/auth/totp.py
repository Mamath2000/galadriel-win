"""Codes à usage unique d'une application d'authentification (RFC 6238 : SHA-1, 6 chiffres, 30 s) et codes de secours,
avec la bibliothèque standard seulement."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
import struct
from urllib.parse import quote, urlencode

PERIOD = 30
DIGITS = 6
DRIFT = 1  # périodes de décalage acceptées de chaque côté
ISSUER = "Galadriel"

RECOVERY_CODES = 10
RECOVERY_LENGTH = 10
# ni 0/O ni 1/I : ces codes se recopient à la main
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode()


def code_at(secret: str, step: int) -> str:
    """Le code du pas de temps `step` (RFC 4226, troncature dynamique)."""
    digest = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), hashlib.sha1).digest()
    at = digest[-1] & 0x0F
    return str((struct.unpack(">I", digest[at : at + 4])[0] & 0x7FFFFFFF) % 10**DIGITS).zfill(DIGITS)


def clean(code: str) -> str:
    """Le code tel que saisi, sans espace ni tiret, en majuscules."""
    return "".join(c for c in (code or "").upper() if c.isascii() and c.isalnum())


def is_totp(code: str) -> bool:
    """`code` nettoyé : celui d'une application, sinon c'est un code de secours."""
    return len(code) == DIGITS and code.isdigit()


def matching_step(secret: str, code: str, timestamp: float) -> int | None:
    """Le pas de temps d'un code valable à cet instant, ou None."""
    if not is_totp(code):
        return None
    now, found = int(timestamp) // PERIOD, None
    try:
        for step in range(max(0, now - DRIFT), now + DRIFT + 1):
            if hmac.compare_digest(code_at(secret, step), code):
                found = step
    except (binascii.Error, ValueError):
        return None
    return found


def uri(secret: str, username: str) -> str:
    """Adresse `otpauth:` à montrer en QR code."""
    label = quote(f"{ISSUER}:{username}", safe="")
    params = {"secret": secret, "issuer": ISSUER, "algorithm": "SHA1", "digits": DIGITS, "period": PERIOD}
    return f"otpauth://totp/{label}?{urlencode(params)}"


def new_recovery_codes() -> list[str]:
    half = RECOVERY_LENGTH // 2

    def one() -> str:
        text = "".join(secrets.choice(_ALPHABET) for _ in range(RECOVERY_LENGTH))
        return f"{text[:half]}-{text[half:]}"

    return [one() for _ in range(RECOVERY_CODES)]
